import json
import math
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit
from wsgiref.util import setup_testing_defaults

from backend import airspace, keys, sources
from backend.app import ASSETS, Dashboard

TOKEN = "test-token+511/only="
AIR = "test-air-secret"
NOW = 1800000000


def fixture(host, path, params=None, headers=None):
    if path == "/alerts/active":
        alert = dict(status="Actual", messageType="Update", event="High Surf Warning",
                     sent="2027-01-15T07:20:00Z", expires="2027-01-15T09:00:00Z",
                     geocode={"UGC": ["CAZ006"]}, description="* WHAT...Large waves. * WHEN...Today.")
        return {"features": [{"properties": dict(alert, **change)} for change in [
            {}, {"status": "Test"}, {"geocode": {"SAME": ["006037"]}},
            {"ends": "2027-01-15T07:30:00Z"}, {"messageType": "Cancel"},
        ]]}
    if path.startswith("/points/"):
        return {"properties": {"forecast": "https://api.weather.gov/gridpoints/MTR/85,105/forecast"}}
    if path.startswith("/gridpoints/"):
        return {"properties": {"periods": [
            {"startTime": "2027-01-15T00:00:00-08:00", "endTime": "2027-01-15T06:00:00-08:00",
             "name": "Overnight", "shortForecast": "Fog", "temperature": 51, "temperatureUnit": "F"},
        ]}}
    if path == "/transit/servicealerts":
        if params["agency"] == "BA":
            return {"Entities": [{"Id": "1", "Alert": {
                "HeaderText": {"Translations": [{"Text": "BART delay"}]}}}]}
        text = {"Translations": [{"Language": "es", "Text": "Autobús"},
                                 {"Language": "en", "Text": "F Market shuttle"}]}
        return {"Entities": [{"Id": str(i), "Alert": {"HeaderText": text, "ActivePeriods": periods}}
                             for i, periods in enumerate([
                                 [{"End": NOW - 1}, {"Start": NOW + 60, "End": NOW + 600}],
                                 [{"End": NOW - 10}], [{"Start": NOW + 4 * 86400}],
                             ])]}
    if path == "/traffic/events":
        return {"pagination": {"next": "?api_key=" + TOKEN},
                "events": [{"status": "ACTIVE", "headline": "Ramp closed", "url": TOKEN,
                            "areas": [{"name": "San Francisco"}], "roads": [{"name": "US-101"}]},
                           {"status": "ARCHIVED", "headline": "Old closure"}]}
    if path == "/v1/sensors":
        return {"fields": ["pm2.5_10minute", "sensor_index", "last_seen"],
                "data": [[16.6, 62233, NOW - 60]]}
    raise AssertionError(path)


class KeyTests(unittest.TestCase):
    def test_storage_rotation_override_and_permissions(self):
        with TemporaryDirectory() as folder, patch.object(keys, "KEY_DIR", Path(folder) / "private"), \
                patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(keys.load_key("511"))
            keys.save_key("511", TOKEN)
            file = keys.KEY_DIR / "511.key"
            self.assertEqual(file.stat().st_mode & 0o777, 0o600)
            self.assertEqual(keys.load_key("511"), TOKEN)
            keys.save_key("511", "rotated")
            self.assertEqual(keys.load_key("511"), "rotated")
            self.assertEqual(list(keys.KEY_DIR.iterdir()), [file])
            file.chmod(0o644)
            with self.assertRaises(PermissionError):
                keys.load_key("511")
            os.environ["SF511_API_KEY"] = TOKEN
            self.assertEqual(keys.load_key("511"), TOKEN)
            with self.assertRaises(ValueError):
                keys.save_key("511", "foo\nbar")


class DashboardTests(unittest.TestCase):
    def setUp(self):
        for patcher in (patch.dict(os.environ, SF511_API_KEY=TOKEN, PURPLEAIR_API_KEY=AIR),
                        patch("time.time", return_value=NOW)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.app = self.new_app()

    def new_app(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        with patch.dict(os.environ, PURPLEAIR_CACHE_PATH=str(Path(directory.name) / "air.sqlite3")):
            app = Dashboard()
        if app.air_cache:
            app.air_cache.window = 0
            app.air_cache.spacing = 0
        self.addCleanup(app.workers.shutdown)
        self.addCleanup(app.view_ranker.worker.shutdown)
        return app

    def call(self, path="/api/events", method="GET", query="url=https://example.com"):
        environ = {}
        setup_testing_defaults(environ)
        environ.update(PATH_INFO=path, REQUEST_METHOD=method, QUERY_STRING=query)
        response = []
        body = b"".join(self.app(environ, lambda status, headers: response.append((status, headers))))
        self.assertNotIn(TOKEN.encode(), body)
        self.assertNotIn(AIR.encode(), body)
        return int(response[0][0].split()[0]), body

    @patch("backend.sources.request_json", side_effect=fixture)
    def test_live_contract_and_cache(self, request):
        status, body = self.call()
        self.assertEqual(status, 200)
        result = json.loads(body)
        self.assertEqual(result["failed"], [])
        self.assertEqual(len(result["events"]), 6)
        events = {e["kind"]: e for e in result["events"]}
        self.assertEqual(events["forecast"]["temperature"], "51°F")
        self.assertEqual(events["alert"]["theme"], "surf")
        self.assertEqual(events["alert"]["summary"], "Large waves.")
        self.assertTrue(events["alert"]["urgent"])
        self.assertTrue(events["traffic"]["local"])
        self.assertEqual(events["muni"]["title"], "F Market shuttle")
        self.assertTrue(events["muni"]["planned"])
        self.assertEqual(events["bart"]["title"], "BART delay")
        self.assertEqual(events["air"]["aqi"], 65)
        self.assertEqual(events["air"]["sensor"], 62233)
        self.assertEqual(events["air"]["sent"], (NOW - 60) * 1000)
        self.assertEqual(self.call()[1], body)
        self.assertEqual(request.call_count, 7)
        for call in request.call_args_list:
            host, path, *rest = call.args
            if host == "api.511.org":
                self.assertEqual(rest[0]["api_key"], TOKEN)
                if path.startswith("/transit"):
                    self.assertIn(rest[0]["agency"], ("SF", "BA"))
            elif host == "api.purpleair.com":
                self.assertEqual(rest[1], {"X-API-Key": AIR})
                self.assertEqual(path, "/v1/sensors")
                self.assertEqual(rest[0], {"fields": "last_seen,pm2.5_10minute", "show_only": "62233", "location_type": 0})
            else:
                self.assertEqual(host, "api.weather.gov")
                self.assertNotIn(TOKEN, str(call))
                self.assertNotIn(AIR, str(call))

    @patch("backend.sources.request_json", side_effect=fixture)
    def test_missing_keys_only_request_weather(self, request):
        with patch.dict(os.environ, SF511_API_KEY="", PURPLEAIR_API_KEY=""):
            self.app = self.new_app()
        data = json.loads(self.call()[1])
        self.assertEqual(data["sources"]["Muni"]["status"], "disabled")
        self.assertEqual(data["sources"]["PurpleAir"]["status"], "disabled")
        self.assertEqual(request.call_count, 3)

    def test_partial_failure_and_no_echoed_keys(self):
        def failure(host, path, *args):
            if path == "/traffic/events":
                raise OSError("Sensitive query " + TOKEN)
            if path == "/transit/servicealerts" and args[0]["agency"] == "SF":
                return {"Entities": [{"Alert": {"HeaderText": {"Translations": [{"Text": TOKEN}]}}}]}
            if path == "/v1/sensors":
                raise sources.UpstreamError(429)
            return fixture(host, path, *args)

        with patch("backend.sources.request_json", side_effect=failure) as request:
            status, body = self.call()
            self.assertEqual(status, 200)
            data = json.loads(body)
            self.assertEqual(data["failed"], ["Muni", "Traffic", "PurpleAir"])
            self.assertEqual(data["sources"]["PurpleAir"]["http"], 429)
            self.assertEqual(len(data["events"]), 3)
            self.call()
            self.assertEqual(request.call_count, 7)

    def test_traffic_406_uses_public_511_feed_without_token(self):
        def gateway(host, path, params=None, headers=None):
            if path == "/traffic/events":
                raise sources.UpstreamError(406)
            if host == "api.trams.511.org":
                return {"events": [{"id": "123", "status": "ACTIVE", "event_type": "INCIDENT",
                                    "headline": "CHP : Fog on I-80 in both directions.",
                                    "event_subtypes": ["Fog"], "severity": "Major",
                                    "roads": [{"name": "I-80 W", "state": "SOME_LANES_CLOSED",
                                               "direction": "Eastbound and Westbound"}]}]}
            return fixture(host, path, params, headers)

        with patch("backend.sources.request_json", side_effect=gateway) as request:
            status, body = self.call()
            data = json.loads(body)
            self.assertEqual(status, 200)
            self.assertEqual(data["failed"], [])
            self.assertEqual(data["sources"]["Traffic"]["primaryHttp"], 406)
            self.assertEqual(data["sources"]["Traffic"]["provider"], "511 TRAMS")
            traffic, = [e for e in data["events"] if e["kind"] == "traffic"]
            self.assertEqual(traffic["title"], "I-80 · Fog")
            self.assertEqual(traffic["severity"], "Major")
            self.assertEqual(traffic["roadStates"], ["SOME_LANES_CLOSED"])
            self.assertEqual(self.call()[1], body)
            fallback, = [c for c in request.call_args_list if c.args[0] == "api.trams.511.org"]
            self.assertNotIn(TOKEN, str(fallback))
            self.assertNotIn("api_key", fallback.args[2])
            self.assertEqual(fallback.args[2]["in_effect_on"], "now")

    def test_traffic_errors_remain_visible_and_rate_limit_is_respected(self):
        for code in (406, 429):
            with self.subTest(code=code):
                self.app = self.new_app()
                def failed(host, path, *args):
                    if path == "/traffic/events":
                        raise sources.UpstreamError(code)
                    if path == "/events":
                        raise sources.UpstreamError(503)
                    return fixture(host, path, *args)
                with patch("backend.sources.request_json", side_effect=failed) as request:
                    data = json.loads(self.call()[1])
                    self.assertEqual(data["failed"], ["Traffic"])
                    self.assertEqual(data["sources"]["Traffic"]["http"], 503 if code == 406 else 429)
                    self.assertEqual(request.call_count, 8 if code == 406 else 7)

    @patch("backend.sources.request_json", side_effect=TimeoutError(TOKEN))
    def test_all_failed(self, request):
        self.assertEqual(self.call()[0], 503)

    @patch("backend.sources.request_json")
    def test_airspace_four_or_one(self, request):
        fields = ["pm2.5_10minute", "sensor_index", "longitude", "latitude", "last_seen", "name"]
        for distances, expected in [
                ([11, 3, 2, 1, 10], [3, 2, 1, 4]),
                ([11, 3, 2, 1, 10.001], [3]),
                ([2, 1], [1]),
                ([30, 20], []),
                ([], [])]:
            with self.subTest(distances=distances):
                self.app = self.new_app()
                records = [[i * 10, i + 1, 0, math.degrees(d / airspace.EARTH_MILES), NOW, str(i)]
                           for i, d in enumerate(distances)]
                records += [[100, 100, 0, 0, NOW - 3600, "Stale"],
                            [None, 101, 0, 0, NOW, "Missing PM2.5"],
                            [10, 102, None, 0, NOW, "Missing location"]]
                def in_box(host, path, params, headers):
                    self.assertEqual((host, path), ("api.purpleair.com", "/v1/sensors"))
                    self.assertEqual(params["location_type"], 0)
                    self.assertEqual(headers, {"X-API-Key": AIR})
                    if "show_only" in params:
                        ids = list(map(int, params["show_only"].split(",")))
                        chosen = [r for r in records if r[1] in ids]
                    else:
                        chosen = [r for r in records if params["selat"] <= r[3] <= params["nwlat"]]
                    names = ["sensor_index", *params["fields"].split(",")]
                    return {"fields": names, "data": [[r[fields.index(f)] for f in names] for r in chosen]}
                request.side_effect = in_box
                status, body = self.call("/api/airspace", query="lat=0&lon=0")
                data = json.loads(body)
                self.assertEqual(status, 200)
                if expected:
                    self.assertEqual([s["name"] for s in data["sensors"]], list(map(str, expected)))
                    mean = 10 * sum(expected) / len(expected)
                    self.assertEqual(data["pm25"], mean)
                    self.assertEqual((data["aqi"], data["category"]), sources.pm25_aqi(mean))
                else:
                    self.assertEqual(data["status"], "empty")
                count = request.call_count
                self.assertEqual(self.call("/api/airspace", query="lat=0&lon=0")[1], body)
                self.assertEqual(request.call_count, count)

    @patch("backend.sources.request_json")
    def test_airspace_mixed_cache_ages(self, request):
        lat, lon = airspace.SF
        request.side_effect = [{"fields": ["sensor_index", "latitude", "longitude", "last_seen", "name"],
                                "data": [[i, lat, lon, NOW, str(i)] for i in range(1, 5)]}] + [
            {"fields": ["sensor_index", "last_seen", "pm2.5_10minute"],
             "data": [[i, NOW, value] for i in range(1, 5)]} for value in (10, 20, 30)]
        for age, query, calls in [
                (0, "", 1),
                (299, "max_age=300", 1),
                (300, "", 1),
                (300, "max_age=300", 2),
                (301, "", 2),
                (599, "max_age=300", 2),
                (600, "max_age=60", 2),
                (900, "", 2),
                (1199, "", 2),
                (1200, "", 3)]:
            with self.subTest(elapsed=age, query=query):
                self.app.air_cache.now = lambda: NOW + age
                status, body = self.call("/api/airspace", query=query)
                self.assertEqual(status, 200)
                self.assertEqual(request.call_count, calls + 1)
                self.assertEqual(json.loads(body)["pm25"], calls * 10)

    @patch("backend.sources.request_json")
    def test_airspace_location_and_provider_errors(self, request):
        for query in ("lat=0", "lon=1", "lat=&lon=0", "lat=nan&lon=1",
                      "lat=-91&lon=0", "lat=1&lon=181", "lat=1&lat=2&lon=3"):
            self.assertEqual(self.call("/api/airspace", query=query)[0], 400)
        request.assert_not_called()
        request.side_effect = sources.UpstreamError(429)
        self.assertEqual(self.call("/api/airspace")[0], 503)
        lat, lon = airspace.SF
        self.assertEqual(self.call("/api/airspace", query=f"lat={lat}&lon={lon}")[0], 503)
        request.assert_called_once()
        with patch.dict(os.environ, PURPLEAIR_API_KEY=""):
            self.app = self.new_app()
        status, body = self.call("/api/airspace")
        self.assertEqual((status, json.loads(body)), (503, {"status": "disabled"}))
        request.assert_called_once()

    def test_watch_and_dashboard_share_the_fixed_reading(self):
        def provider(host,path,params=None,headers=None):
            if host != "api.purpleair.com":
                return fixture(host,path,params,headers)
            fields = ["sensor_index", *params["fields"].split(",")]
            sensor = dict(sensor_index=62233,latitude=airspace.SF[0],longitude=airspace.SF[1],
                          name="19th & Noe",last_seen=NOW-60,**{"pm2.5_10minute":16.6})
            if "show_only" in params:
                return {"fields":fields,"data":[[sensor[f] for f in fields]]}
            inside = (params["selat"] <= sensor["latitude"] <= params["nwlat"]
                      and params["nwlng"] <= sensor["longitude"] <= params["selng"])
            return {"fields":fields,"data":[[sensor[f] for f in fields]] if inside else []}

        with patch("backend.sources.request_json",side_effect=provider) as transport:
            dashboard = json.loads(self.call()[1])
            fixed, = [e for e in dashboard["events"] if e["kind"] == "air"]
            watch = json.loads(self.call("/api/airspace")[1])
            self.assertEqual(watch["aqi"],fixed["aqi"])
            self.assertEqual(watch["sensors"][0]["seen"],fixed["sent"])
            reads = [c for c in transport.call_args_list if c.args[0]=="api.purpleair.com"
                     and "show_only" in c.args[2]]
            self.assertEqual(len(reads),1)

    @patch("backend.sources.request_json")
    def test_routes_and_static_boundary(self, request):
        for path in ["/", "/api/health", *("/" + name for name in ASSETS)]:
            self.assertEqual(self.call(path)[0], 200, path)
        for path in ["/.env", "/../backend/keys.py", "/.git/config", "/api/keys", "/js/../.env"]:
            self.assertEqual(self.call(path)[0], 404)
        self.assertEqual(self.call(method="POST")[0], 405)
        self.assertEqual(self.call("/api/health", method="HEAD"), (200, b""))
        request.assert_not_called()

    @patch("backend.sources.request_json", side_effect=fixture)
    def test_expiry_while_cached(self, request):
        self.call()
        with patch("time.time", return_value=NOW + 601):
            self.assertNotIn("muni", [e["kind"] for e in json.loads(self.call()[1])["events"]])
        self.assertEqual(request.call_count, 7)

    @patch("backend.sources.request_json")
    def test_multi_hazard_text_and_times(self, request):
        base = fixture("api.weather.gov", "/alerts/active")["features"][0]["properties"]
        description = ("* WHAT...For the Coastal Flood Warning, flooding expected. "
                       "For the Beach Hazards Statement, breaking waves of 13 to 20 ft. "
                       "For the High Surf Advisory, large breaking waves of 20 to 25 ft on well exposed beaches. "
                       "* WHEN...Saturday until Sunday.")
        request.return_value = {"features": [{"properties": dict(
            base, event=title, description=description, onset="2027-01-15T08:30:00Z",
            ends="2027-01-15T12:00:00Z", id=title
        )} for title in ("Coastal Flood Warning", "Beach Hazards Statement", "High Surf Advisory")]}
        records = list(sources.alerts(NOW * 1000))
        self.assertEqual([r["summary"] for r in records], [
            "flooding expected.", "breaking waves of 13 to 20 ft.",
            "large breaking waves of 20 to 25 ft on well exposed beaches. "
            "Beach Hazards Statement: breaking waves of 13 to 20 ft."])
        for record in records:
            self.assertTrue(record["planned"])
            self.assertEqual(record["start"], sources.timestamp("2027-01-15T08:30:00Z"))
            self.assertEqual(record["end"], sources.timestamp("2027-01-15T12:00:00Z"))
            self.assertEqual(record["expires"], sources.timestamp(base["expires"]))
            self.assertIn("For the Coastal Flood Warning", record["detail"])
        self.assertEqual(list(sources.alerts(sources.timestamp(base["expires"]))), [])

    def test_cached_alerts_stop_at_bulletin_expiry(self):
        event = dict(end=(NOW + 300) * 1000, expires=(NOW + 1) * 1000)
        with patch.object(self.app.feeds["NWS alerts"], "fetch", return_value=[event]), \
                patch.object(self.app.feeds["NWS forecast"], "fetch", return_value=[]), \
                patch.object(self.app.feeds["Muni"], "fetch", return_value=[]), \
                patch.object(self.app.feeds["Traffic"], "fetch", return_value=[]), \
                patch.object(self.app.feeds["PurpleAir"], "fetch", return_value=[]):
            self.assertEqual(self.app.snapshot()["events"], [event])
            with patch("time.time", return_value=NOW + 2):
                self.assertEqual(self.app.snapshot()["events"], [])

    @patch("backend.sources.request_json")
    def test_cancelled_bulletins_and_zone_only_alerts(self, request):
        base = fixture("api.weather.gov", "/alerts/active")["features"][0]["properties"]
        request.return_value = {"features": [
            {"properties": dict(base, id="cancelled")},
            {"properties": dict(base, messageType="Cancel", references=[{"identifier": "cancelled"}])},
            {"properties": dict(base, id="nearby", geocode={},
                                affectedZones=["https://api.weather.gov/zones/forecast/CAZ502"])},
        ]}
        event, = sources.alerts(NOW * 1000)
        self.assertEqual(event["key"], "nws:nearby")
        self.assertFalse(event["local"])

    @patch("backend.sources.request_json")
    def test_reject_forecast_redirect_to_other_host(self, request):
        request.return_value = {"properties": {"forecast": "https://example.org/gridpoints/MTR/1,2/forecast"}}
        with self.assertRaises(ValueError):
            list(sources.forecast(NOW * 1000))
        request.assert_called_once()

    @patch("backend.sources.HTTPSConnection")
    def test_http_encoding_bom_and_redirect(self, connect):
        conn = connect.return_value
        response = conn.getresponse.return_value
        response.status = 200
        response.read.return_value = b'\xef\xbb\xbf{"Entities":[]}'
        self.assertEqual(list(sources.muni(NOW * 1000, TOKEN)), [])
        url = urlsplit(conn.request.call_args.args[1])
        self.assertEqual(parse_qs(url.query)["api_key"], [TOKEN])
        self.assertNotIn(TOKEN, url.query)
        response.status = 302
        with self.assertRaises(sources.UpstreamError):
            list(sources.muni(NOW * 1000, TOKEN))
        self.assertEqual(connect.call_count, 2)
        self.assertEqual(conn.close.call_count, 2)

    @patch("backend.sources.HTTPSConnection")
    def test_traffic_error_body_only_available_in_opt_in_diagnostic(self, connect):
        response = connect.return_value.getresponse.return_value
        response.status = 406
        response.read.return_value = ("Rejected " + TOKEN + " " + urlencode({"api_key": TOKEN})).encode()
        with self.assertRaises(sources.UpstreamError) as normal:
            list(sources.traffic(NOW * 1000, TOKEN))
        self.assertEqual(normal.exception.diagnostic, "")
        response.read.assert_not_called()
        with self.assertRaises(sources.UpstreamError) as debug:
            sources.request_json("api.511.org", "/traffic/events", sources.traffic_parameters(TOKEN), diagnostic=True)
        self.assertIn("Rejected", debug.exception.diagnostic)
        self.assertNotIn(TOKEN, debug.exception.diagnostic)
        self.assertNotIn(urlencode({"api_key": TOKEN}), debug.exception.diagnostic)
        self.assertEqual(debug.exception.args, (406,))
