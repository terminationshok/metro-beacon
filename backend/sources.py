"""Only fixed agency endpoints are reachable. Never forward raw provider responses."""

from datetime import datetime
from hashlib import sha256
from http.client import HTTPSConnection
import json
import math
import re
from decimal import Decimal
from urllib.parse import urlencode, quote, quote_plus

NWS = "api.weather.gov"
USER_AGENT = "MetroBeacon/1.0 (https://github.com/terminationshok/metro-beacon)"
MAX_BYTES = 5 * 1024 * 1024
COUNTIES = {"001", "013", "041", "055", "075", "081", "085", "095", "097"}
BAY_ZONES = {
    "CAZ006", "CAZ502", "CAZ503", "CAZ504", "CAZ505", "CAZ506", "CAZ508",
    "CAZ509", "CAZ510", "CAZ512", "CAZ513", "CAZ514", "CAZ515",
    "CAZ151", "CAZ153", "CAZ155", "CAZ156",
}
SF_FORECAST = "https://forecast.weather.gov/MapClick.php?zoneid=CAZ006"
MUNI_URL = "https://www.sfmta.com/getting-around/muni/muni-alerts"
TRAFFIC_URL = "https://511.org/realtime/traffic"


class UpstreamError(Exception):
    """Report only the HTTP status. Optional diagnostics stay in the local CLI."""

    def __init__(self, status, diagnostic=""):
        super().__init__(status)
        self.diagnostic = diagnostic


def request_json(host, path, params=None, headers=None, diagnostic=False):
    # The traffic service returns JSON as text/plain. Request JSON by query
    # parameter without constraining the gateway's response media type.
    accept = "application/geo+json" if host == NWS else "application/json"
    if path == "/traffic/events" or host == "api.trams.511.org":
        accept = "*/*"
    if params:
        path += "?" + urlencode(params)
    connection = HTTPSConnection(host, timeout=5)
    try:
        connection.request("GET", path, headers={
            "User-Agent": USER_AGENT,
            "Accept": accept,
            **(headers or {}),
        })
        response = connection.getresponse()
        if response.status != 200:  # In particular, never follow redirects carrying secrets.
            message = ""
            if diagnostic:
                # Only the explicit operator diagnostic requests this error body.
                message = response.read(8192).decode("utf-8", errors="replace")
                token = (params or {}).get("api_key")
                if token:
                    for secret in (token, quote(token, safe=""), quote_plus(token, safe=""),
                                   json.dumps(token)[1:-1]):
                        message = message.replace(secret, "[redacted]")
                message = clean("".join(c if c.isprintable() else " " for c in message))[:500]
            raise UpstreamError(response.status, message)
        body = response.read(MAX_BYTES + 1)
        if len(body) > MAX_BYTES:
            raise ValueError("Oversized response")
        return json.loads(body.decode("utf-8-sig"))
    finally:
        connection.close()


def clean(value):
    return " ".join(value.split()) if isinstance(value, str) else ""


def timestamp(value):
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return int(stamp.timestamp() * 1000) if stamp.tzinfo else None
    except (AttributeError, ValueError, OverflowError):
        return None


def rows(data, field):
    values = data[field]
    if not isinstance(values, list):
        raise ValueError("Expected a list")
    return (item for item in values if isinstance(item, dict))


def alert_summary(title, detail, headline=""):
    summary = re.split(r"\s+\*\s*(?:WHERE|WHEN|IMPACTS|ADDITIONAL DETAILS)\b", detail, maxsplit=1, flags=re.I)[0]
    # Multi-hazard CAP bulletins repeat their WHAT section for each event.
    # Use that event's clause, keeping the full bulletin on the reverse.
    clauses = list(re.finditer(
        r"(?:^|(?<=[.!?])\s+)For the ([^,]+?(?:Warning|Advisory|Watch|Statement|Emergency)),\s*",
        summary, flags=re.I))
    if title in ("High Surf Advisory", "High Surf Warning"):
        # Keep measured wave heights with their respective hazards in a shared WHAT section.
        excerpts = []
        for index, clause in enumerate(clauses):
            hazard = clause[1]
            if hazard.casefold() not in (title.casefold(), "beach hazards statement"):
                continue
            stop = clauses[index + 1].start() if index + 1 < len(clauses) else len(summary)
            sentences = re.split(r"(?<=[.!?])\s+(?=[A-Z])", summary[clause.end():stop].strip())
            wave = next((s for s in sentences if re.search(r"\bwaves?\b", s, re.I)
                         and re.search(r"\d\s*(?:ft\b|feet\b)", s, re.I)), None)
            if wave:
                excerpts.append((hazard, wave))
        if any(hazard.casefold() == title.casefold() for hazard, _ in excerpts):
            excerpts.sort(key=lambda item: item[0].casefold() != title.casefold())
            return " ".join(wave if hazard.casefold() == title.casefold() else f"{hazard}: {wave}"
                            for hazard, wave in excerpts)
    for index, clause in enumerate(clauses):
        if clause[1].casefold() == title.casefold():
            stop = clauses[index + 1].start() if index + 1 < len(clauses) else len(summary)
            return summary[clause.end():stop].strip() or headline
    return headline if clauses and headline else summary or headline


def alerts(now):
    data = request_json(NWS, "/alerts/active", {"area": "CA"})
    messages = [item.get("properties") or {} for item in rows(data, "features")]
    current = [p for p in messages if p.get("status") == "Actual"
               and 0 < (timestamp(p.get("sent")) or 0) <= now]
    superseded = {ref["identifier"] for p in current if p.get("messageType") in ("Update", "Cancel")
                  for ref in p.get("references") or [] if isinstance(ref, dict) and ref.get("identifier")}
    for p in current:
        if p.get("id") in superseded or p.get("messageType") not in ("Alert", "Update"):
            continue
        sent = timestamp(p.get("sent"))
        expires = timestamp(p.get("expires"))
        event_end = timestamp(p.get("ends"))
        end = event_end or expires or 0
        start = timestamp(p.get("onset"))
        title = clean(p.get("event"))
        if not title or end <= now or (expires or 0) <= now:
            continue
        codes = p.get("geocode") or {}
        zones = set(codes.get("UGC") or [])
        zones.update(clean(url).rsplit("/", 1)[-1] for url in p.get("affectedZones") or [])
        counties = {s[-3:] for s in codes.get("SAME") or [] if re.fullmatch(r"\d06\d{3}", s)}
        counties.update(s[-3:] for s in zones if re.fullmatch(r"CAC\d{3}", s))
        local = "075" in counties or "CAZ006" in zones
        if not counties & COUNTIES and not zones & BAY_ZONES:
            continue
        area = clean(p.get("areaDesc"))
        detail = re.sub(r"^\*?\s*WHAT\.{2,}\s*", "", clean(p.get("description") or p.get("headline")), flags=re.I)
        summary = alert_summary(title, detail, clean(p.get("headline")))
        vtec = (p.get("parameters") or {}).get("VTEC") or []
        code = re.search(r"\.([A-Z]{4}\.\w{2}\.\w\.\d{4})\.", vtec[0]) if vtec else None
        # VTEC identifies a hazard across updates, but one hazard can span
        # separately issued geographic segments. CAP descriptions can also
        # cover several distinct hazards in a single coastal bulletin.
        coverage = ",".join(sorted(zones | counties)) or area
        office = clean(p.get("sender")) or (code[1][:4] if code else "")
        bulletin = None
        if (coverage and detail and title in ("Coastal Flood Warning", "Coastal Flood Advisory",
                "Beach Hazards Statement", "High Surf Advisory", "High Surf Warning")
                and f"For the {title},".casefold() in detail.casefold()):
            bulletin = sha256(json.dumps([office, coverage, detail]).encode()).hexdigest()
        yield dict(
            kind="alert", source="NWS", theme="surf" if re.search(
                r"surf|beach|coast|tsunami|rip current", title, re.I) else "storm",
            key="nws:" + (code[1] + ":" + coverage if code else clean(p.get("id")) or title + area + str(end)),
            bulletin=bulletin, severity=clean(p.get("severity")),
            sent=sent, end=end, expires=expires, start=start, planned=bool(start and start > now),
            openEnded=event_end is None, local=local, area=area, title=title,
            urgent=p.get("severity") in ("Severe", "Extreme") or title.endswith("Warning"),
            summary=summary,
            detail=" · ".join(filter(None, [area, detail, clean(p.get("instruction"))])),
            url=SF_FORECAST if local else "https://www.weather.gov/mtr/",
        )


def forecast(now):
    point = request_json(NWS, "/points/37.7749,-122.4194")
    match = re.fullmatch(r"https://api\.weather\.gov(/gridpoints/[A-Z]{3}/\d+,\d+/forecast)",
                         point["properties"]["forecast"])
    if not match:
        raise ValueError("Unexpected forecast endpoint")
    data = request_json(NWS, match[1])["properties"]
    for period in rows(data, "periods"):
        start, end = timestamp(period.get("startTime")), timestamp(period.get("endTime"))
        if not start or not end or not start <= now < end or not clean(period.get("shortForecast")):
            continue
        summary = clean(period.get("detailedForecast"))
        temp = period.get("temperature")
        yield dict(
            kind="forecast", theme="storm", source="NWS", local=True, key="forecast",
            sent=timestamp(data.get("updateTime")) or timestamp(data.get("generatedAt")) or start,
            end=end, title=clean(period["shortForecast"]), area="San Francisco",
            period=clean(period.get("name")), summary=summary, detail=summary, url=SF_FORECAST,
            temperature=f"{temp}°{clean(period.get('temperatureUnit'))}" if isinstance(temp, int) else "",
        )
        return
    raise ValueError("No current forecast")


def translated(field):
    values = (field or {}).get("Translations") or []
    for item in values:
        if clean(item.get("Language")).lower().startswith("en") and clean(item.get("Text")):
            return clean(item["Text"])
    return clean(values[0].get("Text")) if values else ""


def transit(now, token, agency):
    bart = agency == "BA"
    data = request_json("api.511.org", "/transit/servicealerts",
                        {"api_key": token, "agency": agency, "format": "json"})
    for item in rows(data, "Entities"):
        alert = item.get("Alert")
        if not alert or item.get("IsDeleted"):
            continue
        title = translated(alert.get("HeaderText"))
        detail = translated(alert.get("DescriptionText")) or title
        if not detail:
            continue
        # One tile per alert, including announced substitutions within the next two days.
        windows = []
        for period in alert.get("ActivePeriods") or [{}]:
            try:
                start = int(period.get("Start") or 0) * 1000
                end = int(period.get("End") or 0) * 1000
            except (TypeError, ValueError):
                continue
            if start <= now + 48 * 3600000 and (not end or end > max(now, start)):
                windows.append((start, end))
        if not windows:
            continue
        start, end = min(windows)
        yield dict(
            kind="bart" if bart else "muni", theme="transit",
            source="BART via 511" if bart else "Muni via 511", local=True,
            routes=[str(e["RouteId"]) for e in alert.get("InformedEntity") or []
                    if isinstance(e, dict) and e.get("RouteId")],
            key=("bart:" if bart else "muni:") + str(item.get("Id") or title or detail),
            area="BART service area" if bart else "San Francisco",
            title=title or "Transit service advisory", summary=detail if detail != title else "",
            detail=detail, planned=start > now, start=start,
            sent=min(start or now, now), syntheticSent=True, end=end or now + 600000, openEnded=not end, url="https://www.bart.gov/schedules/advisories" if bart else MUNI_URL,
        )


def muni(now, token):
    return transit(now, token, "SF")


def bart(now, token):
    return transit(now, token, "BA")


def traffic_parameters(token=None):
    params = {"format": "json", "status": "ACTIVE", "in_effect_on": "now", "limit": 500}
    if token:
        params["api_key"] = token
    return params


def traffic(now, token):
    data = request_json("api.511.org", "/traffic/events", traffic_parameters(token))
    yield from traffic_events(data, now)


def trams_traffic(now):
    # Public agency endpoint. Never pass the gateway token to another host.
    data = request_json("api.trams.511.org", "/events", traffic_parameters())
    yield from traffic_events(data, now)


def highway(name):
    # 511 appends carriageway directions to the route name, e.g. US-101 N.
    match = re.fullmatch(r"(US|I|CA|SR)[ -]?(\d{1,3}[A-Z]?)(?: (?:[NSEW]B?|(?:NORTH|SOUTH|EAST|WEST)BOUND))?",
                         clean(name).upper())
    if match:
        return "-".join(match.groups())


def traffic_events(data, now):
    for item in rows(data, "events"):
        headline = clean(item.get("headline"))
        if item.get("status") != "ACTIVE" or not headline:
            continue
        areas = [clean(a.get("name")) for a in item.get("areas") or []]
        local = any(a.lower() in ("san francisco", "san francisco county") for a in areas)
        roads = [r for r in item.get("roads") or [] if isinstance(r, dict)]
        road = next(filter(None, (clean(r.get("name")) for r in roads)), "")
        # 511 may name one carriageway ("I-80 W") for a two-way incident.
        if any(re.search(r"\bboth\b|bound and \w+bound", clean(r.get("direction")), re.I) for r in roads):
            road = re.sub(r" [NESW]B?$", "", road)
        states = sorted({clean(r.get("state")).upper() for r in roads if clean(r.get("state"))})
        event_type = clean(item.get("event_type")).upper()
        subtypes = [clean(s) for s in item.get("event_subtypes") or [] if clean(s)]
        kind = next(iter(subtypes), event_type.replace("_", " ").title() or "Traffic")
        issued = timestamp(item.get("updated")) or timestamp(item.get("created"))
        event = dict(
            kind="traffic", theme="transit", source="511 Traffic", local=local,
            highways=sorted({route for r in roads if (route := highway(r.get("name")))}),
            trafficType=event_type, severity=clean(item.get("severity")), roadStates=states,
            key="traffic:" + str(item.get("id") or headline), area=", ".join(filter(None, areas)),
            title=" · ".join(filter(None, [road, kind])), summary=headline, detail=headline,
            sent=issued or now, syntheticSent=not issued,
            end=now + 600000, openEnded=True, url=TRAFFIC_URL,
        )
        if event_type == "INCIDENT" and kind.lower() in ("flood", "flooding"):
            routes = {highway(r.get("name")) for r in roads}
            if len(routes) == 1 and None not in routes:
                event["floodRoute"] = routes.pop()
        yield event


def pm25_aqi(value):
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ValueError("Invalid PM2.5 reading")
    # EPA breakpoints (2024), with concentration truncated to tenths.
    concentration = int(Decimal(str(value)) * 10)
    for low, high, first, last, category in (
        (0, 90, 0, 50, "Good"),
        (91, 354, 51, 100, "Moderate"),
        (355, 554, 101, 150, "Unhealthy for sensitive groups"),
        (555, 1254, 151, 200, "Unhealthy"),
        (1255, 2254, 201, 300, "Very unhealthy"),
        (2255, 3254, 301, 500, "Hazardous"),
    ):
        if concentration <= high:
            break
    index = first + (last - first) * (concentration - low) / (high - low)
    return math.floor(index + 0.5), category


def air(now, token):
    data = request_json("api.purpleair.com", "/v1/sensors/62233",
                        {"fields": "last_seen,pm2.5_10minute"}, {"X-API-Key": token})
    sensor = data["sensor"]
    if sensor["sensor_index"] != 62233:
        raise ValueError("Unexpected sensor")
    stats = sensor["stats"]
    value = stats["pm2.5_10minute"]
    aqi, category = pm25_aqi(value)
    sent = int(stats.get("time_stamp", sensor["last_seen"])) * 1000
    if not 0 < sent <= now or sent + 1800000 <= now:
        raise ValueError("Stale or invalid readings")
    yield dict(
        kind="air", theme="air", source="PurpleAir", local=True, key="air",
        area="19th & Noe, San Francisco", sensor=62233, aqi=aqi, pm25=value,
        severity=category, sent=sent, end=sent + 1800000, openEnded=True,
        title=f"PM2.5 AQI · {aqi}",
        summary=f"19th & Noe · {category} · 10-minute average",
        detail=f"19th & Noe (sensor 62233). 10-minute PM2.5 average: {value:.1f} µg/m³. "
               f"US EPA AQI: {aqi} ({category}), using raw PurpleAir measurements.",
        url="https://map.purpleair.com/air-quality-standards-us-epa-aqi?select=62233",
    )
