import argparse
from getpass import getpass
from socketserver import ThreadingMixIn
from wsgiref.simple_server import WSGIServer, make_server

from .app import Dashboard
from .keys import PROVIDERS, save_key


class LocalServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True


def main():
    parser = argparse.ArgumentParser(prog="python3 -m backend", description="Metro Beacon")
    commands = parser.add_subparsers(dest="command")
    store = commands.add_parser("set-key", help="Save or replace a local API key")
    store.add_argument("provider", choices=PROVIDERS)
    commands.add_parser("check", help="Check enabled feeds without printing their data or secrets")
    serve = commands.add_parser("serve", help="Run the local dashboard")
    serve.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    try:
        if args.command == "set-key":
            save_key(args.provider, getpass(f"{args.provider} API key: "))
            print("Saved. Restart the server to reload keys.")
            return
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
