# Metro Beacon

Run the dashboard from the repository root with Python 3.9+ on macOS or Linux.
The development server uses only the Python standard library.

```sh
python3 -m backend serve
```

Open [Metro Beacon](http://127.0.0.1:8000/). Use `serve --port 8080` to change the port.
The main dashboard requests `/api/events` on page load, ranks San Francisco events first,
and shows up to four tiles. Reload to refresh. Opening the HTML directly from disk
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
events currently in effect. PurpleAir reports the median raw concentration in
µg/m³ across nearby outdoor sensors. The main dashboard does not fetch social
feeds or use a paid AI service.

## Operations

- `python3 -m backend check` makes a fresh request to each enabled source and prints status and event count. It exits with code 1 if any enabled feed fails.
- `GET /api/health` checks the process without contacting providers.
- `GET /api/events` returns `events`, `sources`, and `failed`. Each source reports `ok`, `disabled`, or `error`. Successful feeds remain available during a partial outage. If every enabled feed fails, the HTTP status is 503. Times are Unix milliseconds. For `openEnded` events, `end` is a freshness cutoff.
- `python3 -m unittest discover -s tests -v` runs offline tests using sample provider responses.

For deployment, serve only `frontend/html/` from nginx and proxy `/api/` to a WSGI server.
For example, with Gunicorn installed, run `gunicorn --workers 1 --threads 8 --bind 127.0.0.1:8000 'backend.app:Dashboard()'`.
One process shares cached requests across visitors. At continuous use the two 511 feeds
together make at most 48 requests per hour per running process. Restarts, manual checks
and additional processes consume more of the [default 60-request allowance](https://511.org/open-data/faqs).
