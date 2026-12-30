"""Find current public outdoor PurpleAir readings near a point."""

import math
import time

from . import sources

SF = (37.7749, -122.4194)
EARTH_MILES = 3958.7613
MAX_AGE = 1800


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


def bounds(lat, lon, radius):
    # Nearby visitors share a box. Include the full search circle around each
    # visitor even when their position is at the far corner of the grid cell.
    digits = 2 if radius < 10 else 1
    center_lat, center_lon = round(lat, digits), round(lon, digits)
    angle = radius / EARTH_MILES + math.radians(10 ** -digits)
    height = math.degrees(angle)
    north, south = min(90, center_lat + height), max(-90, center_lat - height)
    west, east = -180, 180
    if north < 90 and south > -90:
        width = math.degrees(math.asin(math.sin(angle) / math.cos(math.radians(center_lat))))
        if center_lon - width >= -180 and center_lon + width <= 180:
            west, east = center_lon - width, center_lon + width
    return north, west, south, east


def sensor_rows(box, now, token):
    north, west, south, east = box
    data = sources.request_json("api.purpleair.com", "/v1/sensors", {
        "fields": "name,latitude,longitude,last_seen,pm2.5_10minute",
        "location_type": 0, "max_age": MAX_AGE,
        "nwlat": north, "nwlng": west, "selat": south, "selng": east,
    }, {"X-API-Key": token})
    fields = data["fields"]
    required = {"sensor_index", "latitude", "longitude", "last_seen", "pm2.5_10minute"}
    if not required.issubset(fields) or not isinstance(data["data"], list):
        raise ValueError("Invalid sensor response")
    for row in data["data"]:
        if not isinstance(row, list) or len(row) != len(fields):
            continue
        sensor = dict(zip(fields, row))
        lat, lon = sensor["latitude"], sensor["longitude"]
        value, seen, index = sensor["pm2.5_10minute"], sensor["last_seen"], sensor["sensor_index"]
        if (type(index) is not int or index <= 0
                or type(lat) not in (int, float) or not -90 <= lat <= 90
                or type(lon) not in (int, float) or not -180 <= lon <= 180
                or type(value) not in (int, float) or not math.isfinite(value) or value < 0
                or type(seen) is not int or not now - MAX_AGE * 1000 < seen * 1000 <= now):
            continue
        yield dict(id=index, name=sources.clean(sensor.get("name")) or f"Sensor {index}",
                   lat=lat, lon=lon, pm25=value, seen=seen * 1000)


def reading(lat, lon, get_feed, workers, max_age=None):
    # Expand until the circle contains four sensors or, once the 10-mile
    # threshold is covered, at least one. A box corner alone proves neither.
    for radius in (2, 10, 100, 1000, 12500):
        feed = get_feed(bounds(lat, lon, radius))
        if feed is None:
            return {"status": "busy"}
        state, rows = feed.schedule(workers, max_age=max_age).result()
        if state["status"] != "ok":
            return {"status": "error"}
        cutoff = int(time.time() * 1000) - MAX_AGE * 1000
        nearby = {}
        for row in rows:
            miles = distance(lat, lon, row["lat"], row["lon"])
            if miles <= radius and row["seen"] > cutoff:
                nearby[row["id"]] = dict(id=row["id"], name=row["name"], pm25=row["pm25"],
                                         seen=row["seen"], miles=miles)
        closest = sorted(nearby.values(), key=lambda row: (row["miles"], row["id"]))[:4]
        if len(closest) == 4 and closest[3]["miles"] <= 10:
            selected = closest
        elif radius >= 10 and closest:
            selected = closest[:1]
        else:
            continue
        pm25 = math.fsum(row["pm25"] for row in selected) / len(selected)
        aqi, category = sources.pm25_aqi(pm25)
        return dict(status="ok", pm25=pm25, aqi=aqi, category=category, sensors=selected)
    return {"status": "empty"}
