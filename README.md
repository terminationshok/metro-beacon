# Metro Beacon

Metro Beacon shows San Francisco weather alerts, Muni service changes, traffic incidents, and local air quality. The dashboard groups related notices into four tiles or fewer. Flip a tile and select **Next** to read the individual reports.

## Run locally

From the repository root, start the server with Python 3.9 or later. It uses the standard library.

```sh
python3 -m backend serve
```

Open [localhost:8000](http://127.0.0.1:8000/). To use another port, pass `--port 8080` to `serve`. Weather alerts and forecasts work immediately.

## Data sources

| Source | Coverage | Cache lifetime per process |
| --- | --- | --- |
| [National Weather Service](https://www.weather.gov/documentation/services-web-api) | Bay Area alerts and the San Francisco forecast | 1 minute for alerts, 10 minutes for the forecast |
| [511 transit](https://511.org/open-data/transit) | Muni and BART service changes starting within 48 hours | 4 minutes |
| [511 traffic](https://511.org/open-data/traffic) | Up to 500 active traffic events | 4 minutes |
| [PurpleAir](https://api.purpleair.com/) | 19th & Noe (sensor 62233), 10-minute US EPA PM2.5 AQI calculated from raw readings | 15 minutes |

To enable Muni and traffic, get a [511 token](https://511.org/open-data/token) and run `python3 -m backend set-key 511`. For air quality, run `python3 -m backend set-key purpleair`. Enter each key at the hidden prompt, then restart the backend. PurpleAir requests consume API points.

Keys are stored as plaintext files with owner-only permissions (0600) under `~/.config/metro-beacon/`. Rerun `set-key` to rotate a key. Environment variables override the corresponding files. An empty variable disables the provider.

| Provider | Key file | Environment variable |
| --- | --- | --- |
| 511 | `511.key` | `SF511_API_KEY` |
| PurpleAir | `purpleair.key` | `PURPLEAIR_API_KEY` |
| OpenAI | `openai.key` | `OPENAI_API_KEY` |

## How notices are selected

The local sorter removes expired notices, reserves space for urgent hazards and pins, and prioritizes disruptions such as rail replacements. It groups matching coastal bulletins, numbered-highway reports, and transit notices. When required groups exceed four, the fourth tile pages through the rest. Routine stop moves and single-stop closures remain in the raw feed and can be pinned explicitly.

### Optional OpenAI ranking

Run `python3 -m backend set-key openai` to enable ranking. A visible dashboard requests a ranking check at most once a minute. Visitors see the local or last valid selection while the worker runs. Urgent hazards and pins keep priority. The worker selects groups by ID. Notice text, severity, and links come from the original feeds.

The dashboard menu has a per-browser AI switch, enabled by default. Switching it off immediately uses the local board and stops that viewer's ranking checks. The status dot is green when the displayed board uses AI suggestions and gray when it uses local selection or has no live data.

Ranking shares a five-minute cooldown and a limit of 100 attempts per Pacific calendar day across visitors and manual runs. The worker saves its budget and selections under `~/.cache/metro-beacon/`. Set `METRO_BEACON_AI=0` and restart the backend to use local selection exclusively.

For custom preferences, install a shared profile under the backend user's account. The built-in SF preferences apply when the file is absent.

```sh
mkdir -p -m 700 ~/.config/metro-beacon
install -m 600 /path/to/Metro-beacon-ranking.json ~/.config/metro-beacon/Metro-beacon-ranking.json
```

Use scope `shared_sf_bay_area` for this public dashboard. The optional `pins` array lists exact public event keys in priority order. The profile also accepts `request_defaults.model` and `ranking_instructions`.

To enable personalized AI ranking on a deployment, install the private profile as
`~/.config/metro-beacon/neko-private-v2.json` with mode 0600. Its scope must be
`private_single_user`. Only its `ranking_instructions` are appended to the AI prompt.
The resulting AI selections appear on that deployment's dashboard. The AI can
select and order individual reports within a freeway or transit card, including
omitting reports it considers irrelevant. The local board filters routine and
distant traffic reports and uses its general impact ordering. Keep the profile
outside the repository.

To inspect ranking manually, start the backend and run one of these commands as the same OS user. Add `--port` if the backend uses a different port.

| Command | Result |
| --- | --- |
| `python3 -m backend rank --dry-run` | Preview local choices. This can refresh expired feed caches. |
| `python3 -m backend rank --shadow` | Compare local and AI choices without publishing. An API call may incur charges. |
| `python3 -m backend rank` | Publish the selection, reusing a valid cached result when available. |

## API and diagnostics

- `GET /api/health` checks the backend process without contacting providers.
- [Airspace Beacon](frontend/html/Airspace-Beacon.html) starts in San Francisco. Selecting **Use my location** queries `GET /api/airspace?lat=…&lon=…`. Discovery starts at two miles and expands to ten miles if needed. With four valid outdoor sensors inside ten miles, the backend averages the four closest raw 10-minute PM2.5 concentrations before calculating AQI. Otherwise it uses the closest valid sensor. The fallback beyond ten miles covers previously discovered sensors within 300 miles.

### PurpleAir cache and budgets

The Watch, website and dashboard sensor 62233 share the latest reading per sensor in `~/.cache/metro-beacon/purpleair.sqlite3`. Set `PURPLEAIR_CACHE_PATH` to use a different private directory on a local filesystem shared by the backend workers. Discovery results, including empty areas, are fresh for 24 hours. During failures the service can use metadata verified in the last seven days. Measurements refresh on demand every 15 minutes, or after five minutes for `max_age=300`. An observation expires one hour after the provider last saw the sensor, including during outages.

| Environment setting | Default | Meaning |
| --- | ---: | --- |
| `PURPLEAIR_DAILY_CALLS` | 1000 | Maximum upstream attempts per UTC day across both endpoints |
| `PURPLEAIR_DAILY_DISCOVERIES` | 100 | Sub-limit for geographic and metadata verification requests |
| `PURPLEAIR_DAILY_POINTS` | 25000 | Estimated daily point budget |
| `PURPLEAIR_DISCOVERY_RESERVE_ROWS` | 128 | Rows provisionally reserved before a geographic query |
| `PURPLEAIR_METADATA_ROW_POINTS` | 4 | Provisional field cost per metadata row |
| `PURPLEAIR_MEASUREMENT_ROW_POINTS` | 3 | Provisional field cost per measurement row |

Each admitted request reserves five base points plus estimated row costs. On a readable response the ledger reconciles to the number of rows returned, including rows later rejected for quality. Ambiguous failures retain the reservation. A dense geographic response can exceed its reservation. The ledger covers requests made through this database; PurpleAir's organization billing provides the actual spend. The `usage` table contains daily aggregate counters for up to 31 UTC dates. With the SQLite CLI, `SELECT day, metric, value FROM usage ORDER BY day DESC, metric;` reads those counters without requesting sensor data.
- `GET /api/events` returns notices in `events` and provider status in `sources`. Each group in `board.groups` or `board.overflow` lists indices into the same response's `events` array, with the lead notice first. Available feeds continue to serve during a partial outage. HTTP 503 means every enabled feed failed.
- `GET /api/events?view=1` also schedules a ranking check. The dashboard polls once a minute while visible, or every five seconds while `board.refreshing` is true.
- `GET /api/events?ai=0` returns the local selection without scheduling a ranking check, even if `view=1` is present. Every response includes `localBoard` for the same snapshot so the dashboard can switch off AI immediately.

Times are Unix milliseconds. For NWS alerts, `expires` marks bulletin freshness and `end` marks the expected end of the hazard. For open-ended events, `end` is a freshness cutoff.

Run `python3 -m backend check` to request each enabled feed and print its status and event count. For traffic errors, use `python3 -m backend check-traffic`. A 406 response from the 511 gateway triggers a retry against the public TRAMS feed. Quota and authorization errors leave traffic unavailable.

Run the offline tests from the repository root:

```sh
python3 -m unittest discover -s tests
node --test tests/*.cjs
```

## Deploy with a GitHub webhook

A push to `main` triggers a signed GitHub webhook. The receiver checks the signature, repository name, and branch before queuing the commit. The update script fetches `origin/main`, fast-forwards a clean checkout, and publishes the contents of the committed `frontend/html/` tree directly into the nginx document root. It then restarts the backend and checks `/api/health`. Nginx serves static files and forwards API requests to the backend on loopback.

### Prepare the host

The [deployment examples](examples/deployment/) assume Linux with systemd, Bash, Python 3.9+, Git, tar, rsync, flock, curl, sudo, and nginx. They use a dedicated account and group named `metro-beacon`. Give the account a writable home for provider keys and deployment state. Clone your repository into `/srv/metro-beacon` as that account, check out `main`, and verify it can fetch from `origin` without a password prompt.

Create a dedicated, empty document root at `/var/www/metro-beacon`, writable by the service account and readable by nginx. **The updater uses rsync with deletion enabled.** Files in this directory that are absent from the published frontend will be removed on deployment.

### Install the receiver and services

Run these installation commands from the repository root. First edit the example [receiver](examples/deployment/webhook.py) and replace `OWNER/REPOSITORY` with the GitHub repository's full name. If you choose different paths or a different service account, update the example files together.

```sh
sudo install -d /usr/local/libexec
sudo install -m 0755 examples/deployment/update.sh /usr/local/libexec/metro-beacon-update
sudo install -m 0644 examples/deployment/webhook.py /usr/local/libexec/metro-beacon-webhook.py
sudo install -m 0644 examples/deployment/*.service /etc/systemd/system/
sudo visudo -cf examples/deployment/metro-beacon.sudoers
sudo install -m 0440 examples/deployment/metro-beacon.sudoers /etc/sudoers.d/metro-beacon
```

The [sudoers rule](examples/deployment/metro-beacon.sudoers) allows the updater to restart the dashboard service without an interactive password. Generate a random webhook secret with a password manager and save it as a single line in `/etc/metro-beacon/webhook.secret`. Create the parent directory first. Set the file owner and group to `root:metro-beacon` and its mode to `0640`. Use the same secret in GitHub.

Enable both services and run the [updater](examples/deployment/update.sh) once to populate the web root and verify backend startup.

```sh
sudo systemctl daemon-reload
sudo systemctl enable --now metro-beacon.service metro-beacon-webhook.service
sudo -u metro-beacon -H /usr/local/libexec/metro-beacon-update
```

### Configure nginx and GitHub

1. Adapt the [nginx server block](examples/deployment/nginx.conf) to your domain and existing TLS certificate. Install it in your distribution's enabled nginx configuration, run `sudo nginx -t`, then `sudo systemctl reload nginx`. The exact webhook location forwards both deliveries and commit-status queries.
2. In the repository's **Settings → Webhooks → Add webhook**, enter `https://dashboard.example.com/hooks/metro-beacon` using your domain. Select **application/json**, enter the shared secret, enable SSL verification, and select **Just the push event**. A signed ping should return HTTP 200 in **Recent Deliveries**.
3. For deployment notifications, adapt the [example Actions workflow](examples/deployment/deployment.yml) to your HTTPS endpoint and save it as `.github/workflows/deployment.yml`. In your personal GitHub notification settings, enable **Email** under **Actions** and clear **Only notify for failed workflows** to receive both outcomes for runs you trigger.

### Verify a deployment

Push a commit to `main`. **HTTP 202** in GitHub means the receiver queued the push. The workflow polls the same URL with `?commit=<full-commit-sha>` for up to five minutes. A successful response includes the deployed SHA. Closely spaced pushes can share a deployment when the deployed revision contains each requested commit.

| Symptom | Where to look |
| --- | --- |
| GitHub shows HTTP 401 | Check that GitHub and the receiver use the same secret. Restart the webhook service after rotating the file. |
| The delivery succeeded but the workflow failed or timed out | Read `journalctl -u metro-beacon-webhook.service -n 50`. Check the checkout branch, tracked changes, fetch access, and restart permissions. |
| The dashboard loads but the API is unavailable | Check `curl -fsS http://127.0.0.1:8000/api/health` on the host and read `journalctl -u metro-beacon.service -n 50`. |
