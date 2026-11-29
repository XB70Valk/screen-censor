"""Switch the network-level porn block (hosts file) on or off, from the normal (non-admin) app.

The actual hosts-file change is made by an admin helper installed with admin\\install.ps1
(scheduled task "screen-censor network block", running C:\\Program Files\\screen-censor\\netblock.ps1).
This side only writes the request {"block": true|false} and starts that task; the helper
reports back in logs/netblock_status.json. Without the helper installed, everything here is a
no-op and installed() is False.
"""
from __future__ import annotations

import json
import subprocess
import time

from .config import ROOT

TASK = "screen-censor network block"
REQUEST = ROOT / "logs" / "netblock_request.json"
STATUS = ROOT / "logs" / "netblock_status.json"
_NO_WINDOW = 0x08000000
_installed: bool | None = None


def installed(refresh: bool = False) -> bool:
    global _installed
    if _installed is None or refresh:
        r = subprocess.run(["schtasks", "/query", "/tn", TASK], capture_output=True,
                           creationflags=_NO_WINDOW)
        _installed = r.returncode == 0
    return _installed


def request(block: bool) -> bool:
    """Ask the helper to switch the block on/off. Returns False if it couldn't be asked."""
    if not installed():
        return False
    REQUEST.parent.mkdir(exist_ok=True)
    REQUEST.write_text(json.dumps({"block": bool(block)}), encoding="utf-8")
    r = subprocess.run(["schtasks", "/run", "/tn", TASK], capture_output=True, text=True,
                       creationflags=_NO_WINDOW)
    if r.returncode != 0:
        print(f"[netblock] couldn't start the helper: {(r.stderr or r.stdout).strip()[:160]}")
        return False
    print(f"[netblock] asked the helper to switch the porn block {'ON' if block else 'off'}")
    return True


def status() -> dict:
    """What the helper last did: {installed, blocked, domains, at, error}."""
    out = {"installed": installed(), "blocked": None, "domains": 0, "at": None, "error": None}
    try:
        out.update(json.loads(STATUS.read_text(encoding="utf-8-sig")))
    except (OSError, ValueError):
        pass
    return out


def wait_for(block: bool, timeout: float = 15.0) -> dict:
    """Wait until the helper reports the wanted state (for tests and tools)."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        st = status()
        if st.get("blocked") == block or st.get("error"):
            return st
        time.sleep(0.25)
    return status()


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] in ("on", "off"):
        want = sys.argv[1] == "on"
        if not request(want):
            print("The network block helper isn't installed - run admin\\install.ps1 first.")
        else:
            print(wait_for(want))
    else:
        print(status())
        print("usage: python -m censor.netblock on|off")
