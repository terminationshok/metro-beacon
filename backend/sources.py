"""Only fixed agency endpoints are reachable. Never forward raw provider responses."""

from datetime import datetime
from http.client import HTTPSConnection
import json
import math
import re
from statistics import median
from urllib.parse import urlencode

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
    """Only report a safe status, never the request URL, response body or headers."""


def request_json(host, path, params=None, headers=None):
    if params:
        path += "?" + urlencode(params)
    connection = HTTPSConnection(host, timeout=5)
    try:
        connection.request("GET", path, headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/geo+json" if host == NWS else "application/json",
            **(headers or {}),
        })
        response = connection.getresponse()
        if response.status != 200:  # In particular, never follow redirects carrying secrets.
            raise UpstreamError(response.status)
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
        end = min(timestamp(p.get("ends")) or expires or 0, expires or 0)
        title = clean(p.get("event"))
        if not title or end <= now:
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
        summary = re.split(r"\s+\*\s*(?:WHERE|WHEN|IMPACTS)\b", detail, flags=re.I)[0]
        vtec = (p.get("parameters") or {}).get("VTEC") or []
        code = re.search(r"\.([A-Z]{4}\.\w{2}\.\w\.\d{4})\.", vtec[0]) if vtec else None
        yield dict(
            kind="alert", source="NWS", theme="surf" if re.search(
                r"surf|beach|coast|tsunami|rip current", title, re.I) else "storm",
            key="nws:" + (code[1] if code else clean(p.get("id")) or title + area + str(end)),
            sent=sent, end=end, local=local, area=area, title=title,
            urgent=p.get("severity") in ("Severe", "Extreme") or title.endswith("Warning"),
            summary=summary or clean(p.get("headline")),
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


def muni(now, token):
    data = request_json("api.511.org", "/transit/servicealerts",
                        {"api_key": token, "agency": "SF", "format": "json"})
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
            kind="muni", theme="transit", source="Muni via 511", local=True,
            key="muni:" + str(item.get("Id") or title or detail), area="San Francisco",
            title=title or "Muni service advisory", summary=detail if detail != title else "",
            detail=detail, planned=start > now, start=start,
            sent=min(start or now, now), end=end or now + 600000, openEnded=not end, url=MUNI_URL,
        )


def traffic(now, token):
    data = request_json("api.511.org", "/traffic/events",
                        {"api_key": token, "format": "json", "status": "ACTIVE",
                         "in_effect_on": "now", "limit": 500})
    for item in rows(data, "events"):
        headline = clean(item.get("headline"))
        if item.get("status") != "ACTIVE" or not headline:
            continue
        areas = [clean(a.get("name")) for a in item.get("areas") or []]
        local = any(a.lower() in ("san francisco", "san francisco county") for a in areas)
        roads = [clean(r.get("name")) for r in item.get("roads") or []]
        road = next(filter(None, roads), "")
        kind = clean(item.get("event_type")).replace("_", " ").title() or "Traffic"
        yield dict(
            kind="traffic", theme="transit", source="511 Traffic", local=local,
            key="traffic:" + str(item.get("id") or headline), area=", ".join(filter(None, areas)),
            title=" · ".join(filter(None, [road, kind])), summary=headline, detail=headline,
            sent=timestamp(item.get("updated")) or timestamp(item.get("created")) or now,
            end=now + 600000, openEnded=True, url=TRAFFIC_URL,
        )


def air(now, token):
    data = request_json("api.purpleair.com", "/v1/sensors",
                        {"fields": "pm2.5", "location_type": 0, "max_age": 900,
                         "nwlat": 37.812, "nwlng": -122.52, "selat": 37.708, "selng": -122.36},
                        {"X-API-Key": token})
    index = data["fields"].index("pm2.5")
    samples = [row[index] for row in data["data"] if len(row) > index
               and isinstance(row[index], (int, float)) and math.isfinite(row[index]) and row[index] >= 0]
    if not samples:
        raise ValueError("No current readings")
    sent = int(data.get("data_time_stamp") or now // 1000) * 1000
    if sent + 1800000 <= now:
        raise ValueError("Stale readings")
    detail = (f"Median of {len(samples)} outdoor sensors around San Francisco. "
              f"Raw PM2.5 readings range from {min(samples):.1f} to {max(samples):.1f} µg/m³.")
    yield dict(
        kind="air", theme="air", source="PurpleAir", local=True, key="air", area="San Francisco",
        sent=sent, end=sent + 1800000, openEnded=True, title=f"PM2.5 · {median(samples):.1f} µg/m³",
        summary=f"Median across {len(samples)} outdoor sensors.", detail=detail,
        url="https://map.purpleair.com/",
    )
