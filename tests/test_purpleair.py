"""Offline acquisition, cost and concurrency tests. No PurpleAir credential is used."""
from concurrent.futures import ThreadPoolExecutor
import multiprocessing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from email.utils import formatdate

from backend import airspace, purpleair, sources

NOW = 1800000000


def sample(sid, lat=0, lon=0, value=12.5, seen=NOW):
    return dict(sensor_index=sid, latitude=lat, longitude=lon, name=f"Station {sid}",
                last_seen=seen, **{"pm2.5_10minute": value})


class Provider:
    def __init__(self, rows):
        self.rows = rows
        self.calls = []
        self.error = None

    def __call__(self, host, path, params, headers):
        assert (host, path) == ("api.purpleair.com", "/v1/sensors")
        assert params["location_type"] == 0
        assert headers == {"X-API-Key": "secret"}
        self.calls.append(params.copy())
        if self.error:
            raise self.error
        fields = ["sensor_index", *params["fields"].split(",")]
        if "show_only" in params:
            ids = set(map(int, params["show_only"].split(",")))
            rows = [r for r in self.rows if r["sensor_index"] in ids]
        else:
            assert params["fields"] == purpleair.DISCOVERY
            rows = [r for r in self.rows
                    if params["selat"] <= r["latitude"] <= params["nwlat"]
                    and params["nwlng"] <= r["longitude"] <= params["selng"]]
        return {"fields": fields, "data": [[r[f] for f in fields] for r in rows]}

    def batches(self):
        return [list(map(int,p["show_only"].split(","))) for p in self.calls if "show_only" in p]


def process_read(path, ids, barrier, output):
    provider = Provider([sample(i) for i in range(101, 107)])
    cache = purpleair.Cache("secret", path, clock=lambda: NOW, spacing=0)
    with patch.object(sources, "request_json", side_effect=provider):
        barrier.wait(8)
        output.put((sorted(cache.measure(ids, 900)), provider.batches()))


class AcquisitionTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "air.sqlite3"
        self.now = NOW
        self.cache = self.open()
        self.provider = Provider([sample(i, lon=i/1000) for i in range(1, 7)])
        self.transport = sources.request_json
        mock = patch.object(sources, "request_json", side_effect=self.provider)
        mock.start()
        self.addCleanup(mock.stop)

    def open(self):
        return purpleair.Cache("secret", self.path, clock=lambda: self.now, window=0, spacing=0)

    def read(self, lat=0, lon=0):
        return airspace.reading(lat, lon, self.cache)

    def test_cold_warm_restart_and_shared_fixed_sensor(self):
        self.provider.rows[0]["sensor_index"] = 62233
        first = self.read()
        self.assertEqual([s["id"] for s in first["sensors"]], [62233,2,3,4])
        self.assertEqual(len(self.provider.calls), 2)
        self.assertEqual(self.provider.calls[1]["fields"], purpleair.READING)
        self.cache = self.open()
        for _ in range(100):
            self.assertEqual(self.read(), first)
        self.assertIn(62233, self.cache.measure([62233], 900))
        self.assertEqual(len(self.provider.calls), 2)
        metrics = self.cache.diagnostics()
        self.assertEqual(metrics["sensor_rows"], 10)
        self.assertEqual(metrics["estimated_points"], 5+6*4+5+4*3)
        self.assertEqual(metrics["airspace_requests"], 101)

    def test_movement_overlap_and_nearer_station_across_boundary(self):
        self.read()
        self.read(lon=.00001)
        old = [p for p in self.provider.calls if "show_only" not in p]
        self.read(lon=.017)
        new = [p for p in self.provider.calls if "show_only" not in p][len(old):]
        self.assertTrue(new)
        self.assertTrue(all(p["nwlng"] >= old[0]["selng"] for p in new))
        paid_ids = [i for batch in self.provider.batches() for i in batch]
        self.assertEqual(len(paid_ids), len(set(paid_ids)))
        self.assertEqual(set(paid_ids),set(range(1,7)))
        self.assertEqual(len(self.provider.calls),4)
        self.assertEqual(self.cache.diagnostics()["estimated_points"],62)

    def test_dateline_and_pole(self):
        self.provider.rows = [sample(i, lat=2, lon=-179.999+i*.001) for i in range(1,5)]
        self.assertEqual(len(self.read(2,179.999)["sensors"]), 4)
        for p in self.provider.calls:
            if "nwlat" in p:
                self.assertLess(p["selng"]-p["nwlng"],1)
        self.provider.rows = [sample(i, lat=89.999, lon=90+i) for i in range(1,5)]
        self.assertEqual(len(self.read(90,0)["sensors"]),4)

    def test_empty_and_known_only_fallback(self):
        self.provider.rows = []
        self.assertEqual(self.read(), {"status":"empty"})
        count = len(self.provider.calls)
        self.assertEqual(self.read(), {"status":"empty"})
        self.assertEqual(len(self.provider.calls),count)
        self.provider.rows = [sample(42,lat=1)]
        self.assertEqual(self.read(1)["sensors"][0]["id"],42)
        self.assertEqual(self.read()["sensors"][0]["id"],42)
        self.assertEqual(self.read(7), {"status":"empty"})

    def test_expired_distant_metadata_reverified_by_id(self):
        self.provider.rows = [sample(42, lat=1)]
        self.assertEqual(self.read(1)["sensors"][0]["id"], 42)
        self.now += purpleair.DAY
        self.provider.rows[0].update(latitude=2, last_seen=self.now)
        sensor, = self.read()["sensors"]
        self.assertAlmostEqual(sensor["miles"],airspace.distance(0,0,2,0))
        self.assertTrue(any(p["fields"] == purpleair.DISCOVERY and p.get("show_only") == "42"
                            for p in self.provider.calls))

    def test_empty_then_new_station_after_daily_refresh(self):
        self.provider.rows.clear()
        self.assertEqual(self.read()["status"],"empty")
        self.now += purpleair.DAY
        self.provider.rows.append(sample(9, seen=self.now))
        self.assertEqual(self.read()["sensors"][0]["id"],9)

    def test_partial_batch_and_complete_outage_use_next_valid_candidates(self):
        self.read()
        self.cache.measure([5,6],900)
        self.now += 901
        self.provider.rows[0]["pm2.5_10minute"] = None
        self.provider.rows[1]["pm2.5_10minute"] = None
        self.cache.measure([1,2],900)
        self.provider.error = TimeoutError()
        self.assertEqual([s["id"] for s in self.read()["sensors"]],[3,4,5,6])

    def test_offline_replacements_and_no_old_observation_renewal(self):
        self.read()
        self.now += 901
        self.provider.rows[0]["pm2.5_10minute"] = None
        self.provider.rows[1]["last_seen"] = self.now-3600
        self.assertEqual([s["id"] for s in self.read()["sensors"]],[3,4,5,6])
        self.now = NOW+3600
        self.assertEqual(self.read(),{"status":"empty"})

    def test_failure_retry_and_global_cooldown(self):
        first = self.read()
        self.now += 901
        self.provider.error = sources.UpstreamError(429, retry_after=4000)
        self.assertEqual(self.read(), first)
        calls = len(self.provider.calls)
        self.cache.measure([91],900)
        self.assertEqual(len(self.provider.calls),calls)
        self.now = NOW+3600
        self.assertEqual(self.read()["status"],"error")
        self.assertEqual(len(self.provider.calls),calls)

    def test_retry_after_header_seconds_and_http_date(self):
        with patch.object(sources,"HTTPSConnection") as connect, patch("time.time",return_value=NOW):
            response = connect.return_value.getresponse.return_value
            response.status = 429
            for raw, expected in (("153",153),(formatdate(NOW+85,usegmt=True),85),("invalid",0)):
                response.getheader.return_value = raw
                with self.assertRaises(sources.UpstreamError) as error:
                    # Bypass the fixture's patched entry point for this transport-only test.
                    self.transport("api.purpleair.com","/v1/sensors")
                self.assertEqual(error.exception.retry_after,expected)
    def test_discovery_backoff_and_stale_metadata(self):
        self.read()
        self.now += purpleair.DAY
        for r in self.provider.rows:
            r["last_seen"] = self.now
        good = self.provider.__call__
        def fail_discovery(*args):
            if "show_only" not in args[2]:
                raise OSError()
            return good(*args)
        with patch.object(sources,"request_json",side_effect=fail_discovery) as upstream:
            self.assertEqual(self.read()["status"],"ok")
            self.assertEqual(self.read()["status"],"ok")
            self.assertEqual(upstream.call_count,2)
            self.now = NOW+purpleair.WEEK
            self.assertEqual(self.read()["status"],"error")

    def test_budget_persistence_and_day_rollover(self):
        self.cache.calls = 1
        self.assertEqual(self.read()["status"],"busy")
        self.assertEqual(self.cache.diagnostics()["upstream_requests"],1)
        self.cache = self.open()
        self.cache.points = 1
        self.assertEqual(self.cache.measure([90],900).failure,-1)
        self.now += purpleair.DAY
        self.cache.points = 1000
        self.provider.rows[0]["last_seen"] = self.now
        self.assertIn(1,self.cache.measure([1],900))
        self.assertEqual(self.cache.diagnostics()["upstream_requests"],1)

    def test_concurrent_identical_threads(self):
        self.cache.window = .1
        with ThreadPoolExecutor(8) as pool:
            replies = list(pool.map(lambda _: self.read(), range(8)))
        self.assertTrue(all(r == replies[0] for r in replies))
        self.assertEqual(len(self.provider.calls),2)
        self.assertGreater(self.cache.diagnostics()["coalesced"],0)

    def test_stationary_day_provisional_points(self):
        # Twenty metadata rows, four measured rows per standard refresh.
        self.provider.rows = [sample(i, lon=i/10000) for i in range(1,21)]
        for quarter in range(96):
            self.now = NOW + quarter*900
            for r in self.provider.rows:
                r["last_seen"] = self.now
            self.assertEqual(len(self.read()["sensors"]),4)
        self.assertEqual(len(self.provider.calls),97)
        self.assertEqual(len(self.provider.batches()),96)
        # The workload crosses UTC midnight. Sum the two daily ledgers.
        with self.cache.transaction() as db:
            points, = db.execute("SELECT sum(value) FROM usage WHERE metric='estimated_points'").fetchone()
        self.assertEqual(points,1717)

    def test_superseded_lease_cannot_publish_and_regression_backs_off(self):
        with self.cache.transaction() as db:
            db.execute("INSERT INTO work(kind,id,owner,lease_until) VALUES('measure','1','new',?)",
                       (self.now+20,))
        self.cache.refresh([1],"expired")
        with self.cache.transaction() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM measurements").fetchone()[0],0)
        self.cache.refresh([1],"new")
        self.now += 901
        self.provider.rows[0]["last_seen"] -= 1
        self.assertEqual(self.cache.measure([1],900)[1]["observed_at"],NOW)
        count = len(self.provider.calls)
        self.cache.measure([1],900)
        self.assertEqual(len(self.provider.calls),count)

    def test_partially_overlapping_processes(self):
        ctx = multiprocessing.get_context("spawn")
        barrier, output = ctx.Barrier(3), ctx.Queue()
        requests = [[101,102,103,104],[101,102,103,105],[102,103,105,106]]
        processes = [ctx.Process(target=process_read,args=(self.path,r,barrier,output)) for r in requests]
        for p in processes:
            p.start()
        for p in processes:
            p.join(15)
            if p.is_alive():
                p.terminate()
                p.join()
            self.assertEqual(p.exitcode,0)
        results = [output.get(timeout=2) for _ in processes]
        output.close()
        output.join_thread()
        self.assertCountEqual([r for r,_ in results],requests)
        self.assertCountEqual([i for _, batches in results for batch in batches for i in batch],range(101,107))
