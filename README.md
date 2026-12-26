# Metro Beacon

Run the dashboard from the repository root with Python 3.9+ on macOS or Linux.
The development server uses only the Python standard library.

```sh
python3 -m backend serve
```

Open [Metro Beacon](http://127.0.0.1:8000/). Use `serve --port 8080` to change the port.
The main dashboard requests `/api/events` on page load and every minute. It shows
up to four tiles. Flip a grouped tile and use Next to read each notice. Opening the HTML directly from disk
shows the original static preview.

## Keys

NWS works without a key. To enable Muni and traffic, run the first command below
and paste a [511 token](https://511.org/open-data/token) at the hidden prompt.
The second command enables optional PurpleAir readings and uses PurpleAir API points.
Restart the server after changing either key.

```sh
python3 -m backend set-key 511
python3 -m backend set-key purpleair
```

These commands write **plaintext**, owner-only files (mode 0600) under
`~/.config/metro-beacon/`, outside the repository and the web root.
Rerun a command to rotate a key. Remove the corresponding file to disable it.
A deployment can supply environment variables instead. They override local files,
and an empty variable disables that provider.

| Data | Local file | Environment variable | Cache per process |
| --- | --- | --- | --- |
| [NWS](https://www.weather.gov/documentation/services-web-api) Bay Area alerts and San Francisco forecast | None | None | 60 seconds for alerts, 10 minutes for forecast |
| [Muni service alerts](https://511.org/open-data/transit) and [active traffic events](https://511.org/open-data/traffic) | `511.key` | `SF511_API_KEY` | 150 seconds per endpoint |
| [PurpleAir](https://api.purpleair.com/) outdoor PM2.5 around San Francisco | `purpleair.key` | `PURPLEAIR_API_KEY` | 15 minutes |

Muni includes service changes starting within 48 hours. Traffic covers up to 500
events currently in effect. On HTTP 406 only, the server tries the public
[511 TRAMS events feed](https://api.trams.511.org/) with the same filters and
no token. A successful fallback reports `provider: "511 TRAMS"` and
`primaryHttp: 406` under `sources.Traffic`. Other failures, including quota and
authorization errors, leave the feed unavailable. PurpleAir reports the median raw concentration in
µg/m³ across nearby outdoor sensors. The main dashboard uses official feeds and measurements. The optional ranking worker is the only component that calls OpenAI.

## AI-assisted sorting

The web process always builds a local board. It removes expired records, groups
matching NWS coastal bulletins, reserves urgent SF hazards and pinned event keys,
and prioritizes disruptions such as rail replacements. Active 511 flood reports
on the same numbered highway share one tile across directions and counties
before either sorter runs. Flip the tile and use Next for each report. Routine stop moves,
single-stop closures and generic information links stay in the raw feed and
are excluded from suggestions. Explicit pins still work. The forecast stays in
the header. If required groups exceed four, the fourth tile pages through the rest.
The separate NWS FIFO page is unchanged.

The running Python web process schedules ranking in a single background thread
when a visible dashboard requests `/api/events?view=1`. It checks at most once
per minute while visitors are active and shares the existing agency feed cache.
The board returns immediately after loading the feeds, using local or previously
ranked choices while OpenAI runs in the background. The browser checks again
after five seconds while a ranking is pending, otherwise once a minute. Hidden
tabs stop polling and refresh on becoming visible. Without viewer requests there
are no scheduled feed refreshes or AI calls. No cron job is required.

Plain `/api/events` requests, HEAD requests and health checks do not schedule
ranking. Anyone can view the public dashboard, so the shared cooldown and daily
budget below also apply to viewer-triggered calls.

The optional manual worker remains available for diagnostics. Run it from the
repository root as the same OS user as the web process. It reads
`http://127.0.0.1:8000/api/events` through the server's feed cache. Use `--port`
for another loopback port.

1. Run `python3 -m backend rank --dry-run` for a free local preview. The server
   must be running. This can refresh expired provider caches.
2. For the saved SF editorial preferences, install the **shared** profile outside
   the checkout using the commands below. Built-in SF defaults work without it.
   The optional `pins` array contains exact public event keys in priority order.
   The worker accepts only the `shared_sf_bay_area` scope and rejects profiles
   containing `local_only`. Keep personal profiles offline. The public site has
   no authenticated personal view.
3. Give the backend `OPENAI_API_KEY` through its environment, or use
   `python3 -m backend set-key openai` at a hidden prompt to save an owner-only
   `openai.key` alongside the other keys. The worker reads it on each new call.
4. Open the dashboard to rank automatically. Optionally run
   `python3 -m backend rank --shadow` to compare local and AI choices without
   publishing that result. This may incur API charges. Run
   `python3 -m backend rank` for a manual publish. An unchanged shadow result
   is reusable without another call.

```sh
mkdir -p -m 700 ~/.config/metro-beacon
install -m 600 /path/to/Metro-beacon-ranking.json ~/.config/metro-beacon/Metro-beacon-ranking.json
```

Existing installations can rename `neko-ranking.json` to
`Metro-beacon-ranking.json`. The worker recognizes the old filename if the
new one is absent.

The worker takes an exclusive lock and persists an attempt before each API call.
Shadow and publish share a five-minute cooldown and 100 attempts per Pacific
calendar day. The OpenAI socket timeout is eight seconds. Under
`~/.cache/metro-beacon/` the worker atomically saves the budget and orders.
Unchanged orders renew without another API call. When feeds change, the web
process keeps surviving AI choices by their source event keys while the worker
refreshes the order. New urgent events and pins take precedence, expired or
cleared events disappear, and local suggestions can fill vacated slots.
Retained orders are marked with `board.retained: true` and are never renewed
until the worker validates or replaces the decision. Orders older than 30
minutes or made under different ranking settings are ignored.
Set `METRO_BEACON_AI=0` in the web process and worker environments to stop
AI spending and force immediate local selection after restart.

The worker uses the [Responses API](https://developers.openai.com/api/docs/quickstart)
with [Structured Outputs](https://developers.openai.com/api/docs/guides/structured-outputs).
The shared profile can set `request_defaults.model` (default `gpt-6-luna`) and
`ranking_instructions`. The worker fixes low reasoning effort, 512 output tokens,
`store: false`, no tools and an integer-ID schema. Up to 64 ordinary groups are
sent with compact public fields, reserving representation for different sources
and areas on large feeds. The worker checks the IDs and rechecks the live
snapshot before publishing. Text, URLs and severity always come from the feeds.
The CLI reports choices, cache or fallback status and token counts when available.
Use `python3 -m unittest discover -s tests` and `node --test tests/*.cjs` for offline tests.

## Operations

After restarting the backend, check the deployed
[dashboard](http://sanfranshitshow.com/) and [event response](http://sanfranshitshow.com/api/events).
The following shows the selection mode, traffic source and tile titles without
printing any credentials. Run the same check with the loopback URL to compare
the application against nginx.

```sh
curl -fsS http://sanfranshitshow.com/api/events | python3 -c '
import json, sys
data = json.load(sys.stdin)
print(data["board"]["mode"], data["sources"]["Traffic"])
for group in data["board"]["groups"]:
    print([data["events"][i]["title"] for i in group])'
```

- `python3 -m backend check` makes a fresh request to each enabled source and prints status and event count. It exits with code 1 if any enabled feed fails.
- `python3 -m backend check-traffic` checks the 511 gateway and, on HTTP 406, the public traffic fallback. It prints local HTTP diagnostics with the token redacted; no upstream error body is exposed through the website.
- `GET /api/health` checks the process without contacting providers.
- `GET /api/events` returns `events`, `sources`, `failed` and `board`. Each entry in `board.groups` and `board.overflow` is an array of indices into this response's events with the lead first. `board.mode` is `local` or `ai`. Add `?view=1` for the visible dashboard's heartbeat. `board.refreshing: true` means a ranking check is running in the background and the board is awaiting a fresh decision. Each source reports `ok`, `disabled`, or `error`. Successful feeds remain available during a partial outage. If every enabled feed fails, the HTTP status is 503. Times are Unix milliseconds. For NWS alerts, `expires` is the bulletin freshness cutoff and `end` is the expected hazard end. For `openEnded` events, `end` is a freshness cutoff.
- `python3 -m unittest discover -s tests -v` runs offline tests using sample provider responses.

For deployment, serve only `frontend/html/` from nginx and proxy `/api/` to a WSGI server.
For example, with Gunicorn installed, run `gunicorn --workers 1 --threads 8 --bind 127.0.0.1:8000 'backend.app:Dashboard()'`.
One process shares cached requests across visitors. At continuous use the two 511 feeds
together make at most 48 requests per hour per running process. Restarts, manual checks
and additional processes consume more of the [default 60-request allowance](https://511.org/open-data/faqs).
