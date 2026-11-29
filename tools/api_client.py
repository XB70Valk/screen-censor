"""Control screen-censor through its API. Also a working example for writing your own controller.

    .venv\\Scripts\\python tools\\api_client.py status
    .venv\\Scripts\\python tools\\api_client.py options
    .venv\\Scripts\\python tools\\api_client.py acquire --name "My controller"
    .venv\\Scripts\\python tools\\api_client.py set strictness=max style=black paused=false
    .venv\\Scripts\\python tools\\api_client.py set labels='["FEMALE_BREAST_EXPOSED","BUTTOCKS_EXPOSED"]'
    .venv\\Scripts\\python tools\\api_client.py release            (your settings come back)
    .venv\\Scripts\\python tools\\api_client.py release --keep     (leave the API's settings in place)

Values after "=" are read as JSON when possible (true, 0.3, ["a","b"]), otherwise as text.
The token and port are read from config.toml; override with --token / --port / --host.
Uses only Python's standard library, so it runs with any Python 3.
"""
from __future__ import annotations

import argparse
import json
import sys
import tomllib
import urllib.error
import urllib.request
from pathlib import Path

CONFIG = Path(__file__).resolve().parent.parent / "config.toml"


def call(method: str, path: str, body: dict | None, host: str, port: int, token: str,
         name: str) -> tuple[int, dict]:
    req = urllib.request.Request(
        f"http://{host}:{port}{path}", method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json",
                 "X-Controller": name})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")
    except urllib.error.URLError as e:
        return 0, {"error": f"can't reach screen-censor ({e.reason}).",
                   "fix": "Start it (double-click 'screen-censor' on the desktop) and check "
                          "config.toml [api] enabled = true. A copy started before the API was "
                          "added has to be restarted (tray > Quit, then start it again)."}


def parse_value(text: str):
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["status", "options", "acquire", "release", "set"])
    ap.add_argument("settings", nargs="*", help="name=value pairs for 'set'")
    ap.add_argument("--name", default="api_client", help="controller name shown to the user")
    ap.add_argument("--keep", action="store_true", help="release: keep the API's settings")
    ap.add_argument("--host")
    ap.add_argument("--port", type=int)
    ap.add_argument("--token")
    args = ap.parse_args()

    api_cfg = tomllib.loads(CONFIG.read_text(encoding="utf-8")).get("api", {}) if CONFIG.exists() else {}
    host = args.host or api_cfg.get("host", "127.0.0.1")
    port = args.port or api_cfg.get("port", 8765)
    token = args.token or api_cfg.get("token", "")

    if args.command == "status":
        code, data = call("GET", "/status", None, host, port, token, args.name)
    elif args.command == "options":
        code, data = call("GET", "/options", None, host, port, token, args.name)
    elif args.command == "acquire":
        code, data = call("POST", "/control/acquire", {"controller": args.name}, host, port, token, args.name)
    elif args.command == "release":
        code, data = call("POST", "/control/release", {"keep_settings": args.keep}, host, port, token, args.name)
    else:
        body = {}
        for pair in args.settings:
            if "=" not in pair:
                print(f"expected name=value, got {pair!r}")
                return 2
            k, v = pair.split("=", 1)
            body[k.strip()] = parse_value(v.strip())
        body["controller"] = args.name
        code, data = call("POST", "/settings", body, host, port, token, args.name)
    print(f"HTTP {code}")
    print(json.dumps(data, indent=1))
    return 0 if 200 <= code < 300 else 1


if __name__ == "__main__":
    sys.exit(main())
