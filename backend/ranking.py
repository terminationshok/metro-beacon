"""Pure board selection. Group numbers live only within a single prepared snapshot."""

from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
import json
import re
from zoneinfo import ZoneInfo

PACIFIC = ZoneInfo("America/Los_Angeles")
LIMIT = 4
MAX_CANDIDATES = 64
POLICY_VERSION = 6

MAJOR = re.compile(
    r"\b(shuttles?|replac\w*|substitut\w*|suspend\w*|no service|bus bridge|"
    r"blocking|blocked|all lanes|shutdown|closed|closure|flood\w*|detours?|significant delays?)\b", re.I)
# SFMTA uses short all-caps announcements. Resolve the scope before scoring
# words such as "closed" that can refer to one stop or an entire tunnel.
STOP_CHANGE = re.compile(
    r"\bstop\s+(?:(?:is|has been|temp\.?|temporarily|permanently)\s+)*"
    r"(?:closed|closure|moved|relocat\w*|discontinued)\b|\btemporary stop\b", re.I)
SERVICE_CHANGE = re.compile(
    r"\b(?:shuttles?|bus bridge|replac\w*|substitut\w*|suspend\w*|suspension|"
    r"no (?:train |rail |bus )?service|tunnel (?:closed|closure)|systemwide|"
    r"major delays?|significant delays?)\b", re.I)
INFO_LINK = re.compile(r"\bvisit:?\s+(?:https?://)?(?:www\.)?sfmta\.com/", re.I)
CROSSING = re.compile(
    r"\b(?:bay|golden gate|richmond[- ]san rafael|dumbarton|san mateo|carquinez|"
    r"benicia[- ]martinez) bridge\b|\btunnel\b", re.I)
FULL_CLOSURE = re.compile(
    r"\b(?:all lanes (?:are )?(?:blocked|closed)|(?:bridge|tunnel|highway|freeway|road)"
    r" (?:is )?(?:closed|blocked|closure)|full closure)\b", re.I)
ROUTINE = re.compile(
    r"\b(stop (?:move|relocat)\w*|stop (?:is |has been )?(?:temporarily )?moved|"
    r"routine maintenance|reminder|promotion)\b", re.I)
CLEARED = re.compile(r"\b(?:incident cleared|all clear|service (?:has )?resumed|resolved)\b", re.I)
RESIDUAL = re.compile(r"\b(?:residual|remaining|lingering) delays?\b|\bdelays? (?:remain|continue|persist)", re.I)
NEAR_SF = re.compile(r"\b(?:San Francisco|San Mateo|Marin)\b", re.I)
INNER_EAST_BAY = re.compile(r"\b(?:Oakland|Berkeley|Emeryville|Richmond)\b", re.I)
RAMP = re.compile(r"\b(?:on|off)[ -]?ramp\b|\bramp to\b|\b(?:entering|exiting) at\b", re.I)
SHOULDER = re.compile(r"\b(?:shoulder|center divider)\b", re.I)
THROUGH_LANE = re.compile(r"\blanes? (?:are )?(?:affected|blocked|closed)\b", re.I)


def freeway_relevant(event, text):
    """Filter routine and distant traffic reports for the SF dashboard."""
    ramp = bool(RAMP.search(text))
    full = bool(FULL_CLOSURE.search(text) or "CLOSED" in event.get("roadStates", []))
    severity = event.get("severity", "").lower()
    if SHOULDER.search(text) and not full and not THROUGH_LANE.search(text):
        return False
    if event.get("trafficType") == "CONSTRUCTION" and not re.search(r"\bemergency\b", text, re.I):
        if ramp or not full:
            return False
    nearby = event["local"] or NEAR_SF.search(event.get("area", ""))
    crossing = CROSSING.search(text)
    if nearby or crossing:
        return True
    if INNER_EAST_BAY.search(text) and severity in ("major", "severe", "extreme"):
        return True
    # A distant incident needs a major regional consequence to belong on this board.
    return full and not ramp and severity in ("severe", "extreme")


def digest(data):
    return sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def timestamp(ms):
    return datetime.fromtimestamp(ms / 1000, PACIFIC).isoformat(timespec="seconds")


def impact(event):
    """Return zero for routine filler, negative for a cleared incident."""
    text = event["title"] + " " + event.get("summary", "")
    if event.get("urgent") and event["local"]:
        return 100
    if event["kind"] in ("muni", "bart", "traffic"):
        if event.get("resolved") or CLEARED.search(text):
            if not RESIDUAL.search(text) or re.search(r"\bno (?:residual )?delays?\b", text, re.I):
                return -1
            if group_key(event) == ("freeway",) and not freeway_relevant(event, text):
                return 0
            return 65
        if event["kind"] in ("muni", "bart"):
            if SERVICE_CHANGE.search(text):
                return 85
            if STOP_CHANGE.search(text) or INFO_LINK.search(text):
                return 0
        else:
            if group_key(event) == ("freeway",) and not freeway_relevant(event, text):
                return 0
            crossing = CROSSING.search(text)
            if FULL_CLOSURE.search(text) or "CLOSED" in event.get("roadStates", []):
                return 90 if event["local"] or crossing else 55
            if event.get("trafficType") == "CONSTRUCTION":
                return 40 if event["local"] else 0
            if event.get("severity", "").lower() == "major":
                return 75 if event["local"] else 65 if crossing else 52
            if crossing:
                return 58
        if MAJOR.search(text):
            return 75 if event["local"] else 45
        if ROUTINE.search(text):
            return 0
    if event.get("urgent"):
        return 60
    if event["kind"] == "alert":
        return 70 if event["local"] else 35
    if event["kind"] == "air":
        return 30
    return 50 if event["local"] else 20


def group_key(event):
    if event["kind"] == "alert" and event.get("bulletin"):
        return ("bulletin", event["bulletin"])
    if event["kind"] == "traffic" and (event.get("highways") or event.get("floodRoute")):
        return ("freeway",)
    if event["kind"] in ("muni", "bart"):
        return ("transit",)
    return ("event", event["key"])


def compact(text, size):
    return re.sub(r"(?:https?://|www\.)\S+", "", text, flags=re.I).strip()[:size]


def describe(event):
    data = {
        "source": event["source"], "area": compact(event.get("area", ""), 120),
        "local": event["local"], "state": "upcoming" if event.get("planned") else "active",
        "title": compact(event["title"], 160),
        "impact": compact(event.get("summary", ""), 300),
    }
    if event.get("severity"):
        data["severity"] = event["severity"]
    if event.get("roadStates"):
        data["road_states"] = event["roadStates"]
    if event.get("highways"):
        data["highways"] = event["highways"]
    if event.get("routes"):
        data["routes"] = event["routes"]
    if event.get("start"):
        data["start"] = timestamp(event["start"])
    if not event.get("openEnded"):
        data["end"] = timestamp(event["end"])
    return data


@dataclass
class Plan:
    events: list
    fixed: list
    candidates: list
    unavailable: list
    now: int

    @property
    def slots(self):
        return max(0, LIMIT - len(self.fixed))

    @property
    def needs_ai(self):
        return self.slots > 0 and (len(self.candidates) > 1 or bool(self.report_choices))

    @property
    def report_choices(self):
        choices = {}
        number = len(self.fixed) + len(self.candidates)
        for group_id, group in enumerate(self.candidates, len(self.fixed)):
            if group_key(self.events[group[0]]) in (("freeway",), ("transit",)):
                for offset in range(1, len(group)):
                    choices[number] = (group_id, offset)
                    number += 1
        return choices

    def choice_group(self, choice):
        return self.report_choices.get(choice, (choice, 0))[0]

    def choice_for_key(self, group_id, key):
        group = self.candidates[group_id - len(self.fixed)]
        if self.events[group[0]]["key"] == key:
            return group_id
        for choice, (number, offset) in self.report_choices.items():
            if number == group_id and self.events[group[offset]]["key"] == key:
                return choice
        return None

    def validate(self, ids):
        low = len(self.fixed)
        if (not isinstance(ids, list) or len(ids) > self.slots + len(self.report_choices)
                or any(type(i) is not int or not low <= self.choice_group(i) < low + len(self.candidates) for i in ids)
                or len(set(ids)) != len(ids)
                or len({self.choice_group(i) for i in ids}) > self.slots):
            raise ValueError("Invalid selection")
        return ids

    def selected_groups(self, ids):
        choices = self.report_choices
        groups = {}
        for choice in self.validate(ids):
            number, offset = choices.get(choice, (choice, 0))
            group = self.candidates[number - len(self.fixed)]
            if group_key(self.events[group[0]]) in (("freeway",), ("transit",)):
                groups.setdefault(number, []).append(group[offset])
            else:
                groups[number] = group
        return list(groups.values())

    def board(self, ids=None):
        """Return groups of indices into this response's events, lead first."""
        choices = self.selected_groups(ids) if ids is not None else []
        selected = {self.choice_group(choice) for choice in ids or []}
        # Fill open card slots with distinct, locally relevant coverage.
        covered = {self.events[i]["title"] for group in self.fixed + choices for i in group}
        local_alerts = any(self.events[g[0]]["kind"] == "alert" and self.events[g[0]]["local"]
                           for g in self.fixed + self.candidates)
        for number, group in enumerate(self.candidates, len(self.fixed)):
            if len(choices) == self.slots:
                break
            if number in selected:
                continue
            lead = self.events[group[0]]
            if lead["kind"] == "alert" and not lead["local"]:
                if lead["title"] in covered or (local_alerts and not lead.get("urgent")):
                    continue
            # A travel group omitted by AI may fill a slot with its strongest
            # local report; the AI's selections inside other groups stay intact.
            if ids and group_key(lead) in (("freeway",), ("transit",)):
                group = group[:1]
            choices.append(group)
            covered.update(self.events[i]["title"] for i in group)
        return {"groups": self.fixed[:LIMIT] + choices, "overflow": self.fixed[LIMIT:],
                "mode": "ai" if ids else "local"}

    def fingerprint(self, policy):
        def material(index):
            event = self.events[index]
            fields = describe(event)
            if event["kind"] == "air" and "aqi" in event:
                fields["title"] = event["aqi"] // 10
                fields["impact"] = event["severity"]
            elif event["kind"] == "air" and "median" in event:
                # Small sensor fluctuations and sample counts do not change the decision.
                fields["title"] = int(event["median"] // 5)
                fields["impact"] = event["samples"] > 1
            else:
                fields["text"] = [event["title"], event.get("summary"), event.get("area")]
            return [event["key"], event.get("urgent", False), event.get("severity"), fields]

        groups = [[material(i) for i in group] for group in self.fixed + self.candidates]
        return digest([POLICY_VERSION, policy, self.unavailable, len(self.fixed), groups])

    def model_input(self):
        report_ids = {location: choice for choice, location in self.report_choices.items()}
        def group_data(number, group):
            lead, *others = group
            data = {"id": number, **describe(self.events[lead])}
            kind = group_key(self.events[lead])[0]
            if kind in ("freeway", "transit"):
                data["group_type"] = kind
            if others:
                reports = []
                selectable = (number, 1) in report_ids
                for offset, i in enumerate(others if selectable else others[:8], 1):
                    report = describe(self.events[i])
                    if selectable:
                        report["id"] = report_ids[number, offset]
                    reports.append(report)
                data["also_covers"] = reports
                data["report_count"] = len(group)
            return data

        return {
            "as_of": timestamp(self.now), "slots": self.slots, "unavailable": self.unavailable,
            "fixed": [group_data(i, g) for i, g in enumerate(self.fixed)],
            "candidates": [group_data(i, g) for i, g in enumerate(self.candidates, len(self.fixed))],
        }


def prepare(snapshot, now, pins=()):
    events = list(snapshot["events"])
    latest = {}
    for index, event in enumerate(events):
        if event["kind"] == "forecast":
            continue  # Already in the masthead.
        previous = latest.get(event["key"])
        if previous is None or event["sent"] > events[previous]["sent"]:
            latest[event["key"]] = index

    groups, scores = {}, {}
    for i in latest.values():
        e = events[i]
        if (e["end"] <= now or e.get("expires", e["end"]) <= now
                or e.get("cancelled") or e.get("superseded")):
            continue
        if e.get("start") and e.get("planned") != (e["start"] > now):
            # Cached feeds may cross an onset while the worker is running.
            events[i] = e = dict(e, planned=e["start"] > now)
        scores[i] = impact(e)
        if scores[i] > 0 or (scores[i] == 0 and e["key"] in pins):
            groups.setdefault(group_key(e), []).append(i)

    def priority(i):
        e = events[i]
        return (-scores[i], bool(e.get("planned")), e.get("severity") != "Extreme",
                (e.get("start") or 0) * (1 if e.get("planned") else -1), e["key"])

    warnings, pinned, ordinary = [], [], []
    pin_order = {key: n for n, key in enumerate(pins)}
    for group in groups.values():
        group.sort(key=priority)
        positions = [pin_order[events[i]["key"]] for i in group if events[i]["key"] in pin_order]
        if any(events[i].get("urgent") and events[i]["local"] for i in group):
            warnings.append(group)
        elif positions:
            pinned.append((min(positions), group))
        elif scores[group[0]]:
            ordinary.append(group)

    warnings.sort(key=lambda g: priority(g[0]))
    ordinary.sort(key=lambda g: priority(g[0]))
    if len(ordinary) > MAX_CANDIDATES:
        # Reserve the strongest representative per source and area before filling by impact.
        sources, areas = {}, {}
        for group in ordinary:
            lead = events[group[0]]
            sources.setdefault(lead["source"], group[0])
            areas.setdefault((lead["source"], lead.get("area")), group[0])
        priority_ids = [*sources.values(), *areas.values(), *(g[0] for g in ordinary)]
        keep = set(list(dict.fromkeys(priority_ids))[:MAX_CANDIDATES])
        ordinary = [g for g in ordinary if g[0] in keep]
    unavailable = sorted(k for k, v in snapshot["sources"].items() if v["status"] != "ok")
    # Choose the face after reserving and ordering groups by their strongest hazard.
    # A flood warning still reserves its tile when the surf advisory leads it.
    for group in groups.values():
        if len(group) > 1 and events[group[0]].get("bulletin"):
            surf_order = {"High Surf Warning": 0, "High Surf Advisory": 1}
            group.sort(key=lambda i: surf_order.get(events[i]["title"], 2))
    return Plan(events, warnings + [g for _, g in sorted(pinned)], ordinary, unavailable, now)
