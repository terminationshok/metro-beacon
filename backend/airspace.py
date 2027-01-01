"""Find current public outdoor PurpleAir readings near a point."""

import heapq
from itertools import islice
import math
import sqlite3
from . import sources
from .purpleair import Busy, DAY, Unavailable, WEEK

SF = (37.7749, -122.4194)
EARTH_MILES = 3958.7613


def coordinates(query):
    if "lat" not in query and "lon" not in query:
        return SF
    point = []
    for key, limit in (("lat", 90), ("lon", 180)):
        values = query.get(key, [])
        if len(values) != 1:
            raise ValueError("Expected one latitude and longitude")
        value = float(values[0])
        if not -limit <= value <= limit:
            raise ValueError("Coordinates out of range")
        point.append(value)
    return tuple(point)


def distance(lat, lon, other_lat, other_lon):
    half_lat = math.radians(other_lat - lat) / 2
    half_lon = math.radians(other_lon - lon) / 2
    a = (math.sin(half_lat) ** 2 + math.cos(math.radians(lat))
         * math.cos(math.radians(other_lat)) * math.sin(half_lon) ** 2)
    return 2 * EARTH_MILES * math.asin(math.sqrt(min(1, a)))


def boxes(lat, lon, radius):
    """Outward-snapped envelope in integer microdegrees, split at the dateline."""
    angle = radius / EARTH_MILES
    height = math.degrees(angle)
    north, south = min(90, lat + height), max(-90, lat - height)
    if north == 90 or south == -90:
        intervals = [(-180, 180)]
    else:
        width = math.degrees(math.asin(min(1, math.sin(angle) / math.cos(math.radians(lat)))))
        west, east = lon - width, lon + width
        if west < -180:
            intervals = [(-180, east), (west + 360, 180)]
        elif east > 180:
            intervals = [(west, 180), (-180, east - 360)]
        else:
            intervals = [(west, east)]
    return [(math.floor(south*100)*10000, math.floor(w*100)*10000,
             math.ceil(north*100)*10000, math.ceil(e*100)*10000) for w, e in intervals]


def nearest(lat, lon, radius, cache, envelopes):
    candidates = []
    for row in cache.candidates(envelopes):
        miles = distance(lat, lon, row["lat"], row["lon"])
        if miles <= radius + 1e-9:
            candidates.append((miles, row["sensor_id"], row["name"], row["verified"]))
    heapq.heapify(candidates)
    verifications = 0
    while candidates:
        miles, sid, name, verified = heapq.heappop(candidates)
        if radius == 300 and verified <= cache.now()-DAY:
            if verifications >= 16:
                raise Busy()
            verifications += 1
            try:
                cache.verify_known(sid)
            except (Unavailable, sources.UpstreamError, Busy):
                # Only an unexpired directory entry with a valid reading may be used.
                if verified > cache.now()-WEEK:
                    yield miles, sid, name
                continue
            row = cache.sensor(sid)
            if row:
                updated = distance(lat,lon,row["lat"],row["lon"])
                if updated <= radius + 1e-9:
                    heapq.heappush(candidates,(updated,sid,row["name"],row["verified"]))
        else:
            yield miles, sid, name


def reading(lat, lon, cache, ttl=900):
    checked = {}
    discovery_left = 16
    failure = None
    discovery_failed = False
    try:
        cache.count("airspace_requests")
        for radius in (2, 10, 300):
            envelopes = boxes(lat, lon, radius)
            if radius <= 10 and not discovery_failed:
                for box in envelopes:
                    try:
                        discovery_left -= cache.cover(box, discovery_left)
                    except (Busy, Unavailable, sources.UpstreamError) as exc:
                        # A failed expansion must not discard valid readings found
                        # in the smaller circle or verified by another client.
                        failure = -1 if isinstance(exc, Busy) else 503
                        discovery_failed = True
                        break
            candidates = nearest(lat, lon, radius, cache, envelopes)
            target = 1 if radius == 300 else 4
            selected = []
            while len(selected) < target:
                batch = list(islice(candidates, target - len(selected)))
                if not batch:
                    break
                missing = [sid for _, sid, _ in batch if sid not in checked]
                if len(checked) + len(missing) > 64:
                    raise Busy()
                if missing:
                    checked.update(dict.fromkeys(missing))
                    result = cache.measure(missing, ttl)
                    failure = result.failure or failure
                    checked.update(result)
                for miles, sid, name in batch:
                    value = checked[sid]
                    if value and cache.valid(value["observed_at"]):
                        selected.append(dict(id=sid, name=name, miles=miles,
                                             seen=value["observed_at"] * 1000,
                                             pm25=value["pm25_10minute"]))
            selected = [row for row in selected if cache.valid(row["seen"] / 1000)]
            if len(selected) < 4 and radius == 2:
                continue
            if selected:
                selected = selected if len(selected) == 4 else selected[:1]
                pm25 = math.fsum(row["pm25"] for row in selected) / len(selected)
                aqi, category = sources.pm25_aqi(pm25)
                return dict(status="ok", pm25=pm25, aqi=aqi, category=category, sensors=selected)
        if failure:
            cache.raise_failure(failure)
        return {"status": "empty"}
    except Busy:
        return {"status": "busy"}
    except (Unavailable, sources.UpstreamError, sqlite3.Error):
        return {"status": "error"}
