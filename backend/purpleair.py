"""Demand-driven PurpleAir directory, latest readings and shared request accounting."""
from contextlib import closing, contextmanager
from pathlib import Path
import math
import os
import random
import sqlite3
import time
import uuid

from . import sources

DAY = 86400
WEEK = 7 * DAY
HOUR = 3600
DISCOVERY = "name,latitude,longitude,last_seen"
READING = "last_seen,pm2.5_10minute"
SCHEMA = """
CREATE TABLE IF NOT EXISTS sensors(
 sensor_id INTEGER PRIMARY KEY, lat REAL, lon REAL, name TEXT, last_seen INTEGER,
 discovered INTEGER, verified INTEGER);
CREATE INDEX IF NOT EXISTS location ON sensors(lat,lon);
CREATE TABLE IF NOT EXISTS coverage(
 region TEXT PRIMARY KEY,s INTEGER,w INTEGER,n INTEGER,e INTEGER,
 verified INTEGER,sensor_count INTEGER);
CREATE TABLE IF NOT EXISTS measurements(
 sensor_id INTEGER PRIMARY KEY,pm25_10minute REAL,observed_at INTEGER,fetched_at INTEGER);
CREATE TABLE IF NOT EXISTS work(
 kind TEXT,id TEXT,owner TEXT,lease_until REAL DEFAULT 0,retry_after REAL DEFAULT 0,
 failure_count INTEGER DEFAULT 0,status INTEGER DEFAULT 0,PRIMARY KEY(kind,id));
CREATE VIEW IF NOT EXISTS sensor_measurements AS
 SELECT m.*,coalesce(w.retry_after,0) AS retry_after,coalesce(w.failure_count,0) AS failure_count
 FROM measurements m LEFT JOIN work w ON w.kind='measure' AND w.id=cast(m.sensor_id AS TEXT)
 UNION ALL SELECT cast(w.id AS INTEGER),NULL,NULL,NULL,w.retry_after,w.failure_count
 FROM work w WHERE w.kind='measure' AND NOT EXISTS
 (SELECT 1 FROM measurements m WHERE m.sensor_id=cast(w.id AS INTEGER));
CREATE TABLE IF NOT EXISTS usage(day INTEGER,metric TEXT,value INTEGER,PRIMARY KEY(day,metric));
CREATE TABLE IF NOT EXISTS state(id INTEGER PRIMARY KEY,cooldown REAL DEFAULT 0,
 next_request REAL DEFAULT 0,pruned INTEGER DEFAULT 0);
INSERT OR IGNORE INTO state(id) VALUES(1);
"""


class Busy(Exception):
    pass


class Unavailable(Exception):
    pass


class MeasurementResult(dict):
    """Valid rows plus any transient failure encountered while filling this batch."""
    failure = None


def subtract(box, cover):
    """Return the nonempty rectangles left after clipping cover out of box."""
    s, w, n, e = box
    a, b, c, d = max(s, cover[0]), max(w, cover[1]), min(n, cover[2]), min(e, cover[3])
    if a >= c or b >= d:
        return [box]
    pieces = [(s,w,a,e), (c,w,n,e), (a,w,c,b), (a,d,c,e)]
    return [p for p in pieces if p[0] < p[2] and p[1] < p[3]]


def gaps(box, rectangles):
    pieces = [box]
    for rect in rectangles:
        pieces = [part for piece in pieces for part in subtract(piece, rect)]
        if len(pieces) > 64:
            raise Busy()
    return pieces


def bump(db, day, metric, amount=1):
    db.execute("""INSERT INTO usage VALUES(?,?,?) ON CONFLICT(day,metric)
                  DO UPDATE SET value=value+excluded.value""", (day, metric, amount))


class Cache:
    def __init__(self, token, path=None, *, clock=None, window=0.15, spacing=1.0):
        self.token = token
        default = Path.home() / ".cache/metro-beacon/purpleair.sqlite3"
        self.path = Path(path or os.getenv("PURPLEAIR_CACHE_PATH", default))
        self.now = clock or (lambda: time.time())
        self.window = window
        self.spacing = spacing
        # Provisional field costs; geographic row counts cannot be known in advance.
        self.calls = int(os.getenv("PURPLEAIR_DAILY_CALLS", "1000"))
        self.points = int(os.getenv("PURPLEAIR_DAILY_POINTS", "25000"))
        self.discoveries = int(os.getenv("PURPLEAIR_DAILY_DISCOVERIES", "100"))
        self.discovery_rows = int(os.getenv("PURPLEAIR_DISCOVERY_RESERVE_ROWS", "128"))
        self.cost = {"discover": int(os.getenv("PURPLEAIR_METADATA_ROW_POINTS", "4")),
                     "measure": int(os.getenv("PURPLEAIR_MEASUREMENT_ROW_POINTS", "3"))}
        if any(v < 0 for v in (self.calls,self.points,self.discoveries,*self.cost.values())) or self.discovery_rows < 1:
            raise ValueError("Invalid PurpleAir budget")
        self.path.parent.mkdir(mode=0o700, exist_ok=True, parents=True)
        os.close(os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600))
        with closing(self.connect()) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)

    def connect(self):
        db = sqlite3.connect(self.path, isolation_level=None, timeout=3)
        db.row_factory = sqlite3.Row
        return db

    @contextmanager
    def transaction(self):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    def valid(self, seen):
        return seen is not None and self.now()-HOUR < seen <= self.now()

    def count(self, metric):
        now = int(self.now())
        with self.transaction() as db:
            bump(db, now//DAY, metric)
            if db.execute("SELECT pruned FROM state").fetchone()[0] < now-HOUR:
                db.execute("DELETE FROM coverage WHERE verified<=?", (now-WEEK,))
                db.execute("DELETE FROM sensors WHERE verified<=?", (now-WEEK,))
                db.execute("DELETE FROM measurements WHERE fetched_at<=?", (now-WEEK,))
                db.execute("DELETE FROM work WHERE max(lease_until,retry_after)<?", (now-DAY,))
                db.execute("DELETE FROM usage WHERE day<?", (now//DAY-30,))
                db.execute("UPDATE state SET pruned=?", (now,))

    def diagnostics(self):
        with closing(self.connect()) as db:
            return dict(db.execute("SELECT metric,value FROM usage WHERE day=?", (int(self.now())//DAY,)))

    def fetch(self, kind, params, expected):
        now = int(self.now())
        day = now//DAY
        reserve = 5 + expected*self.cost[kind]
        with self.transaction() as db:
            usage = dict(db.execute("SELECT metric,value FROM usage WHERE day=?", (day,)))
            state = db.execute("SELECT cooldown,next_request FROM state").fetchone()
            if state["cooldown"] > self.now():
                raise sources.UpstreamError(429)
            if (usage.get("upstream_requests",0) >= self.calls or
                    usage.get("estimated_points",0) + reserve > self.points or
                    kind == "discover" and usage.get("discover_requests",0) >= self.discoveries):
                raise Busy()
            dispatch = max(self.now(), state["next_request"])
            if dispatch - self.now() > 2:
                raise Busy()
            db.execute("UPDATE state SET next_request=?", (dispatch + self.spacing,))
            bump(db, day, "estimated_points", reserve)
            bump(db, day, kind+"_requests")
            bump(db, day, "upstream_requests")
        fields = DISCOVERY if kind == "discover" else READING
        try:
            delay = dispatch - self.now()
            if delay > 0:
                time.sleep(delay)
                with self.transaction() as db:
                    if db.execute("SELECT cooldown FROM state").fetchone()[0] > self.now():
                        bump(db, day, "estimated_points", -reserve)
                        bump(db, day, kind+"_requests", -1)
                        bump(db, day, "upstream_requests", -1)
                        blocked = True
                    else:
                        blocked = False
                if blocked:
                    raise Busy()
            data = sources.request_json("api.purpleair.com", "/v1/sensors",
                                        dict(params, fields=fields, location_type=0),
                                        {"X-API-Key":self.token})
            names, rows = data["fields"], data["data"]
            if (not isinstance(names,list) or not isinstance(rows,list) or
                    not {"sensor_index", *fields.split(",")}.issubset(names)):
                raise ValueError("Incomplete response")
            with self.transaction() as db:
                bump(db,day,"estimated_points",(len(rows)-expected)*self.cost[kind])
                bump(db,day,"sensor_rows",len(rows))
            if len(rows) > 4096 or any(not isinstance(r,list) or len(r)!=len(names) for r in rows):
                raise ValueError("Incomplete or excessive rows")
            return [dict(zip(names,row)) for row in rows]
        except Exception as exc:
            with self.transaction() as db:
                bump(db,day,"failed_requests")
                if isinstance(exc,sources.UpstreamError):
                    status = exc.args[0]
                    if status in (429,401,402,403) or exc.retry_after:
                        delay = max(exc.retry_after, 60 if status == 429 else 900)
                        db.execute("UPDATE state SET cooldown=max(cooldown,?)",(self.now()+delay,))
            raise

    def work(self, db, kind, key):
        return db.execute("SELECT * FROM work WHERE kind=? AND id=?", (kind,str(key))).fetchone()

    def finish(self, db, kind, key, owner, error):
        # A lease token fences writes from a worker whose lease expired.
        row = self.work(db,kind,key)
        if not row or row["owner"] != owner:
            return False
        if error is None:
            db.execute("DELETE FROM work WHERE kind=? AND id=?", (kind,str(key)))
        else:
            count = row["failure_count"]+1
            delay = min(3600, 30 * 2**min(count-1,8)) * random.uniform(1,1.2)
            status = error.args[0] if isinstance(error,sources.UpstreamError) else (
                -1 if isinstance(error,Busy) else 0 if error == "missing" else 503)
            db.execute("""UPDATE work SET owner=NULL,lease_until=0,retry_after=?,failure_count=?,status=?
                          WHERE kind=? AND id=?""",(self.now()+delay,count,status,kind,str(key)))
        return True

    @staticmethod
    def raise_failure(status):
        if status == -1:
            raise Busy()
        raise sources.UpstreamError(status or 503)

    def coverage(self, db, box, age):
        s,w,n,e = box
        return list(db.execute("""SELECT s,w,n,e FROM coverage WHERE verified>? AND
                                  n>? AND e>? AND s<? AND w<?""",(self.now()-age,s,w,n,e)))

    def cover(self, box, limit):
        attempts = 0
        deadline = time.monotonic()+7
        counted = False
        while True:
            now = self.now()
            owner = uuid.uuid4().hex
            with self.transaction() as db:
                remaining = gaps(box,self.coverage(db,box,DAY))
                if not counted:
                    bump(db,int(now)//DAY,"metadata_misses" if remaining else "metadata_hits")
                    counted = True
                if not remaining:
                    return attempts
                piece = remaining[0]
                key = ",".join(map(str,piece))
                row = self.work(db,"discover",key)
                if row and row["retry_after"] > now:
                    self.raise_failure(row["status"])
                wait = row and row["lease_until"] > now
                if not wait:
                    if attempts >= limit:
                        raise Busy()
                    if not row and db.execute("SELECT count(*) FROM work").fetchone()[0] >= 4096:
                        raise Busy()
                    db.execute("""INSERT INTO work(kind,id,owner,lease_until) VALUES('discover',?,?,?)
                                  ON CONFLICT(kind,id) DO UPDATE SET owner=excluded.owner,
                                  lease_until=excluded.lease_until""",(key,owner,now+20))
                    if row and row["failure_count"]:
                        bump(db,int(now)//DAY,"retries")
            if wait:
                if time.monotonic() >= deadline:
                    raise Busy()
                time.sleep(.03)
                continue
            attempts += 1
            s,w,n,e = (v/1e6 for v in piece)
            try:
                rows = self.fetch("discover",dict(selat=s,nwlng=w,nwlat=n,selng=e,max_age=WEEK),
                                  self.discovery_rows)
                valid = self.metadata(rows,s,w,n,e)
                with self.transaction() as db:
                    if not self.finish(db,"discover",key,owner,None):
                        continue
                    now = int(self.now())
                    old = list(db.execute("SELECT sensor_id FROM sensors WHERE lat BETWEEN ? AND ? AND lon BETWEEN ? AND ?",(s,n,w,e)))
                    db.executemany("DELETE FROM sensors WHERE sensor_id=?", (r for r in old if r[0] not in valid))
                    db.executemany("""INSERT INTO sensors VALUES(?,?,?,?,?,?,?) ON CONFLICT(sensor_id)
                                      DO UPDATE SET lat=excluded.lat,lon=excluded.lon,name=excluded.name,
                                      last_seen=excluded.last_seen,verified=excluded.verified""",
                                   ((*v,now,now) for v in valid.values()))
                    db.execute("INSERT OR REPLACE INTO coverage VALUES(?,?,?,?,?,?,?)",(key,*piece,now,len(valid)))
                    if (db.execute("SELECT count(*) FROM sensors").fetchone()[0]>100000 or
                            db.execute("SELECT count(*) FROM coverage").fetchone()[0]>20000):
                        raise Busy()
            except Exception as exc:
                with self.transaction() as db:
                    self.finish(db,"discover",key,owner,exc)
                    if isinstance(exc, Busy):
                        bump(db, int(self.now())//DAY, "deferred_discoveries")
                if isinstance(exc,(Busy,sources.UpstreamError)):
                    raise
                raise Unavailable() from exc

    def metadata(self, rows, south, west, north, east):
        result = {}
        for row in rows:
            sid, lat, lon = row["sensor_index"], row["latitude"], row["longitude"]
            if (type(sid) is int and sid > 0 and type(lat) in (float,int)
                    and type(lon) in (float,int) and south <= lat <= north and west <= lon <= east):
                name = sources.clean(row["name"]) or f"Sensor {sid}"
                if self.token in name:
                    raise ValueError("Invalid sensor name")
                seen = row["last_seen"] if type(row["last_seen"]) is int else None
                result[sid] = (sid,lat,lon,name[:256],seen)
        return result

    def candidates(self, envelopes, age=WEEK):
        result = {}
        with closing(self.connect()) as db:
            for box in envelopes:
                s,w,n,e = (v/1e6 for v in box)
                for row in db.execute("""SELECT * FROM sensors WHERE verified>? AND
                                      lat BETWEEN ? AND ? AND lon BETWEEN ? AND ?""",
                                      (self.now()-age,s,n,w,e)):
                    result[row["sensor_id"]] = row
        return result.values()

    def verify_known(self, sid):
        """Recheck a distant directory entry by ID without widening geographic discovery."""
        key = str(sid)
        owner = uuid.uuid4().hex
        deadline = time.monotonic() + 7
        while True:
            now = self.now()
            with self.transaction() as db:
                sensor = db.execute("SELECT verified FROM sensors WHERE sensor_id=?", (sid,)).fetchone()
                if sensor is None or sensor[0] > now-DAY:
                    return
                row = self.work(db,"verify",key)
                if row and row["retry_after"] > now:
                    self.raise_failure(row["status"])
                if not row or row["lease_until"] <= now:
                    db.execute("""INSERT INTO work(kind,id,owner,lease_until) VALUES('verify',?,?,?)
                            ON CONFLICT(kind,id) DO UPDATE SET owner=excluded.owner,
                            lease_until=excluded.lease_until""", (key,owner,now+20))
                    break
            if time.monotonic() >= deadline:
                raise Busy()
            time.sleep(.03)
        try:
            rows = self.fetch("discover", {"show_only":key,"max_age":WEEK}, 1)
            records = self.metadata(rows, -90, -180, 90, 180)
            with self.transaction() as db:
                if self.finish(db,"verify",key,owner,None):
                    if sid in records:
                        _,lat,lon,name,seen = records[sid]
                        db.execute("""UPDATE sensors SET lat=?,lon=?,name=?,last_seen=?,verified=?
                                      WHERE sensor_id=?""", (lat,lon,name,seen,int(self.now()),sid))
                    else:
                        db.execute("DELETE FROM sensors WHERE sensor_id=?", (sid,))
        except Exception as exc:
            with self.transaction() as db:
                self.finish(db,"verify",key,owner,exc)
            if isinstance(exc,(Busy,sources.UpstreamError)):
                raise
            raise Unavailable() from exc

    def sensor(self, sid):
        with closing(self.connect()) as db:
            return db.execute("SELECT * FROM sensors WHERE sensor_id=?", (sid,)).fetchone()

    def measure(self, ids, ttl):
        """Queue misses once, then let any waiting caller drain an available batch."""
        result = MeasurementResult()
        pending = set(ids)
        deadline = time.monotonic()+7
        first = True
        while pending:
            now = self.now()
            with self.transaction() as db:
                for sid in sorted(pending):
                    r = db.execute("SELECT * FROM measurements WHERE sensor_id=?", (sid,)).fetchone()
                    valid = r and self.valid(r["observed_at"])
                    fresh = valid and r["fetched_at"]+ttl > now
                    row = self.work(db,"measure",sid)
                    if row and row["retry_after"] > now and row["status"] == 0:
                        fresh = False
                    if first:
                        bump(db,int(now)//DAY,"measurement_hits" if fresh else "measurement_misses")
                    if fresh or row and row["retry_after"] > now:
                        pending.remove(sid)
                        if valid and (fresh or row["status"] != 0):
                            result[sid] = r
                        elif row and row["status"]:
                            result.failure = row["status"]
                        continue
                    if row and row["lease_until"] > now:
                        if first:
                            bump(db,int(now)//DAY,"coalesced")
                    else:
                        if row and row["failure_count"]:
                            bump(db,int(now)//DAY,"retries")
                        db.execute("""INSERT INTO work(kind,id,owner,lease_until) VALUES('measure',?,'queued',?)
                            ON CONFLICT(kind,id) DO UPDATE SET owner='queued',lease_until=excluded.lease_until""",
                                   (str(sid),now+20))
            if not pending:
                return result
            if first:
                time.sleep(self.window)
            first = False
            owner = uuid.uuid4().hex
            with self.transaction() as db:
                batch = [int(r[0]) for r in db.execute("""SELECT id FROM work WHERE kind='measure'
                        AND owner='queued' AND lease_until>? ORDER BY rowid LIMIT 32""",(self.now(),))]
                db.executemany("UPDATE work SET owner=?,lease_until=? WHERE kind='measure' AND id=?",
                               ((owner,self.now()+20,str(sid)) for sid in batch))
            if batch:
                self.refresh(batch,owner)
            elif time.monotonic() >= deadline:
                raise Busy()
            else:
                time.sleep(.025)
        return result

    def refresh(self, batch, owner):
        values = {}
        error = None
        try:
            rows = self.fetch("measure", {"show_only":",".join(map(str,batch))}, len(batch))
            for r in rows:
                sid, seen, value = r["sensor_index"], r["last_seen"], r["pm2.5_10minute"]
                if (type(sid) is int and sid in batch and type(seen) is int and self.valid(seen)
                        and type(value) in (float,int) and math.isfinite(value) and value>=0):
                    values[sid] = (value,seen)
        except Exception as exc:
            error = exc
        with self.transaction() as db:
            if isinstance(error, Busy):
                bump(db, int(self.now())//DAY, "deferred_measurement_batches")
            for sid in batch:
                if sid in values:
                    previous = db.execute("SELECT observed_at FROM measurements WHERE sensor_id=?",
                                          (sid,)).fetchone()
                    if previous and previous[0] > values[sid][1]:
                        # A regressed observation cannot replace the newer cached value.
                        if self.finish(db, "measure", sid, owner, Unavailable()):
                            bump(db, int(self.now())//DAY, "regressed_observations")
                        continue
                if not self.finish(db,"measure",sid,owner,error or (None if sid in values else "missing")):
                    continue
                if error is None and sid not in values:
                    # A successful outdoor-only check supersedes an earlier
                    # reading if the sensor disappeared or stopped reporting.
                    db.execute("DELETE FROM measurements WHERE sensor_id=?", (sid,))
                if sid in values:
                    value,seen = values[sid]
                    db.execute("""INSERT INTO measurements VALUES(?,?,?,?) ON CONFLICT(sensor_id)
                               DO UPDATE SET pm25_10minute=excluded.pm25_10minute,observed_at=excluded.observed_at,
                               fetched_at=excluded.fetched_at WHERE excluded.observed_at>=observed_at""",
                               (sid,value,seen,int(self.now())))
                    db.execute("UPDATE sensors SET last_seen=max(coalesce(last_seen,0),?) WHERE sensor_id=?", (seen,sid))
