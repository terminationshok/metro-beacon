"""WSGI application with demand-driven feed and ranking caches."""

from concurrent.futures import ThreadPoolExecutor, wait
import json
import mimetypes
from pathlib import Path
from threading import Lock
import time
from urllib.parse import parse_qs, quote

from . import airspace, purpleair, ranker, sources
from .keys import load_key

WEB = Path(__file__).resolve().parents[1] / "frontend" / "html"
ASSETS = {
    "index.html", "css/dashboard.css", "js/dashboard.js", "js/ranking.js", "js/live.js",
    "nws.html", "css/nws.css", "js/nws.js", "js/feeds.js",
    "Airspace-Beacon.html", "js/airspace.js", "css/airspace.css",
    "images/air-quality.webp", "images/muni.jpg", "images/surf.webp", "images/weather-atlas.jpg",
    "about.html", "css/about.css", "favicon.ico", "favicon.svg", "apple-touch-icon.png",
    "site.webmanifest",
    *(f"icons/favicon-{size}.png" for size in (16, 32, 48, 64, 96, 128, 256)),
    *(f"icons/apple-touch-icon-{size}.png" for size in (57, 60, 72, 76, 114, 120, 144, 152, 167, 180)),
    *(f"icons/icon-{size}.png" for size in (72, 96, 128, 144, 152, 192, 384, 512)),
    "icons/maskable-192.png", "icons/maskable-512.png",
}


class Feed:
    def __init__(self, fetch, ttl, token=None, fallback_406=None):
        self.fetch = fetch
        self.fallback_406 = fallback_406
        self.ttl = ttl
        self.token = token
        self.refreshed_at = 0
        self.pending = None
        self.lock = Lock()

    def schedule(self, workers, max_age=None):
        ttl = self.ttl if max_age is None else min(max_age, self.ttl)
        with self.lock:
            if self.pending is None or (self.pending.done() and time.monotonic() >= self.refreshed_at + ttl):
                self.pending = workers.submit(self.refresh)
            return self.pending

    def refresh(self):
        now = int(time.time() * 1000)
        try:
            state = {"status": "ok", "checked": now}
            try:
                events = list(self.fetch(now, self.token) if self.token else self.fetch(now))
            except sources.UpstreamError as exc:
                if exc.args[0] != 406 or self.fallback_406 is None:
                    raise
                events = list(self.fallback_406(now))
                state.update(provider="511 TRAMS", primaryHttp=406)
            # Drop even selected upstream fields if they echo a credential.
            if self.token:
                body = json.dumps(events, ensure_ascii=False)
                if any(secret in body for secret in {
                    json.dumps(self.token)[1:-1], quote(self.token, safe="")
                }):
                    raise ValueError("Credential echoed by source")
            return state, events
        except sources.UpstreamError as exc:
            return {"status": "error", "http": exc.args[0], "checked": now}, []
        except Exception as exc:
            # Exceptions can contain the original request URL, including the API key.
            return {"status": "error", "reason": type(exc).__name__, "checked": now}, []
        finally:
            # Cache failures too so repeated page loads cannot exhaust a provider's quota.
            self.refreshed_at = time.monotonic()


class Dashboard:
    def __init__(self):
        token = load_key("511")
        air_key = load_key("purpleair")
        self.air_cache = purpleair.Cache(air_key) if air_key else None
        self.feeds = {
            "NWS alerts": Feed(sources.alerts, 60),
            "NWS forecast": Feed(sources.forecast, 600),
            # Three endpoints share one token: at most 45 requests per hour.
            "BART": Feed(sources.bart, 240, token) if token else None,
            "Muni": Feed(sources.muni, 240, token) if token else None,
            "Traffic": Feed(sources.traffic, 240, token, fallback_406=sources.trams_traffic) if token else None,
            "PurpleAir": Feed(self.fixed_air, 0, air_key) if air_key else None,
        }
        self.workers = ThreadPoolExecutor(max_workers=len(self.feeds))
        self.view_ranker = ranker.ViewRanker(self.snapshot)

    def fixed_air(self, now, token):
        self.air_cache.count("dashboard_requests")
        result = self.air_cache.measure([62233], 900)
        row = result.get(62233)
        if row is None:
            if result.failure:
                self.air_cache.raise_failure(result.failure)
            raise ValueError("No current sensor reading")
        yield sources.air_event(row["pm25_10minute"], row["observed_at"] * 1000)

    def snapshot(self):
        tasks = {name: feed.schedule(self.workers) for name, feed in self.feeds.items() if feed}
        done, _ = wait(tasks.values(), timeout=8)
        now = int(time.time() * 1000)
        events, states = [], {}
        for name in self.feeds:
            if name not in tasks:
                states[name] = {"status": "disabled"}
            elif tasks[name] not in done:
                states[name] = {"status": "error", "reason": "timeout"}
            else:
                states[name], items = tasks[name].result()
                events.extend(item for item in items if item["end"] > now
                              and item.get("expires", item["end"]) > now)
        failed = [name for name, state in states.items() if state["status"] == "error"]
        return {"events": events, "sources": states, "failed": failed}

    def __call__(self, environ, start_response):
        path = environ["PATH_INFO"]
        method = environ["REQUEST_METHOD"]
        status = "200 OK"
        mime = "application/json"
        headers = [("X-Content-Type-Options", "nosniff"), ("Cache-Control", "no-cache")]
        if method not in ("GET", "HEAD"):
            status, body = "405 Method Not Allowed", b'{"error":"read only"}'
            headers.append(("Allow", "GET, HEAD"))
        elif path == "/api/events":
            query = parse_qs(environ.get("QUERY_STRING", ""))
            use_ai = "0" not in query.get("ai", [])
            result = self.snapshot()
            ranker.attach_board(result, int(time.time() * 1000), use_ai=use_ai)
            if not any(s["status"] == "ok" for s in result["sources"].values()):
                status = "503 Service Unavailable"
            elif (use_ai and method == "GET" and query.get("view") == ["1"]
                  and self.view_ranker.request()):
                if result["board"]["mode"] == "local" or result["board"].get("retained"):
                    result["board"]["refreshing"] = True
            body = json.dumps(result, allow_nan=False).encode()
        elif path == "/api/airspace":
            headers = [("X-Content-Type-Options", "nosniff"), ("Cache-Control", "private, no-store")]
            query = parse_qs(environ.get("QUERY_STRING", ""), keep_blank_values=True)
            try:
                point = airspace.coordinates(query)
            except ValueError:
                status, result = "400 Bad Request", {"status": "invalid-location"}
            else:
                max_age = 300 if query.get("max_age") == ["300"] else None
                result = (airspace.reading(*point, self.air_cache, max_age or 900)
                          if self.feeds["PurpleAir"] else {"status": "disabled"})
                if result["status"] in ("disabled", "error", "busy"):
                    status = "503 Service Unavailable"
            body = json.dumps(result, allow_nan=False).encode()
        elif path == "/api/health":
            body = b'{"status":"ok"}'
        elif path == "/" or (path.startswith("/") and path[1:] in ASSETS):
            name = "index.html" if path == "/" else path[1:]
            body = (WEB / name).read_bytes()
            mime = ("application/manifest+json" if name == "site.webmanifest"
                    else mimetypes.guess_type(name)[0] or "application/octet-stream")
        else:
            status, body = "404 Not Found", b'{"error":"not found"}'
        start_response(status, headers + [("Content-Type", mime), ("Content-Length", str(len(body)))])
        return [] if method == "HEAD" else [body]
