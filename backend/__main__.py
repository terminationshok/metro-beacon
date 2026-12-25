import argparse
import json
from getpass import getpass
from socketserver import ThreadingMixIn
from wsgiref.simple_server import WSGIServer, make_server

from .app import Dashboard
from .keys import PROVIDERS, load_key, save_key
from . import ranker, sources


class LocalServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True


def main():
    parser = argparse.ArgumentParser(prog="python3 -m backend", description="Metro Beacon")
    commands = parser.add_subparsers(dest="command")
    store = commands.add_parser("set-key", help="Save or replace a local API key")
    store.add_argument("provider", choices=PROVIDERS)
    commands.add_parser("check", help="Check enabled feeds without printing their data or secrets")
    commands.add_parser("check-traffic", help="Diagnose the 511 Traffic HTTP response locally")
    rank = commands.add_parser("rank", help="Rank the loopback dashboard once")
    rank.add_argument("--port", type=int, default=8000)
    mode = rank.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Preview local picks without OpenAI or writes")
    mode.add_argument("--shadow", action="store_true", help="Compare AI picks without publishing")
    serve = commands.add_parser("serve", help="Run the local dashboard")
    serve.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    if args.command == "rank":
        try:
            report = ranker.run(args.port, args.shadow, args.dry_run)
        except Exception as exc:
            # Never print provider responses, paths, prompts, or credentials.
            report = {"status": "fallback", "error": type(exc).__name__}
            if isinstance(exc, ranker.StatusError):
                report["http"] = exc.args[0]
        print(json.dumps(report))
        raise SystemExit(int(report["status"] in ("fallback", "missing-key")))
    try:
        if args.command == "set-key":
            save_key(args.provider, getpass(f"{args.provider} API key: "))
            print("Saved." if args.provider == "openai" else "Saved. Restart the server to reload keys.")
            return
        if args.command == "check-traffic":
            token = load_key("511")
            if not token:
                parser.error("No 511 key configured")
            try:
                data = sources.request_json("api.511.org", "/traffic/events",
                                            sources.traffic_parameters(token), diagnostic=True)
                print("511 gateway HTTP 200,", len(list(sources.rows(data, "events"))), "events")
                return
            except sources.UpstreamError as exc:
                print("511 gateway HTTP", exc.args[0], exc.diagnostic)
                if exc.args[0] != 406:
                    raise SystemExit(1)
            except Exception as exc:
                print("511 gateway", type(exc).__name__)
                raise SystemExit(1)
            try:
                data = sources.request_json("api.trams.511.org", "/events", sources.traffic_parameters())
                print("511 TRAMS fallback HTTP 200,", len(list(sources.rows(data, "events"))), "events")
                return
            except sources.UpstreamError as exc:
                print("511 TRAMS fallback HTTP", exc.args[0])
            except Exception as exc:
                print("511 TRAMS fallback", type(exc).__name__)
            raise SystemExit(1)
        app = Dashboard()
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    if args.command == "check":
        result = app.snapshot()
        for name, state in result["sources"].items():
            print(name, state["status"], state.get("http", state.get("reason", "")))
        print(len(result["events"]), "events")
        raise SystemExit(int(bool(result["failed"])))
    try:
        server = make_server("127.0.0.1", getattr(args, "port", 8000), app, server_class=LocalServer)
    except (OSError, OverflowError) as exc:
        parser.error(f"Could not start local server: {exc}")
    with server:
        print(f"Metro Beacon at http://127.0.0.1:{server.server_port}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
