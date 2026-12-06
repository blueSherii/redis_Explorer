"""Capture real Connection Manager screenshots for docs/assets/connection-manager/.

Renders the shipped component (``src.connection.ui.dialog.ConnectionEditorDialog``)
the way a host application would — with ``on_test`` wired to a live PING
against a throwaway Redis — then captures the actual Tk window surfaces via
macOS ``screencapture -l`` (per-window capture reads the composited surface
directly — it works even while the console is on the login/lock screen, where
full-screen and ``-R`` region captures return black or fail outright).

Prerequisites (macOS):
  * repo dependencies plus Quartz::
      uv run --with pyobjc-framework-quartz ...
  * a throwaway redis-server on 127.0.0.1:6399 (db untouched otherwise)::
      redis-server --port 6399 --bind 127.0.0.1 --save '' --appendonly no --daemonize yes

Usage — run from the repository root::

    uv run --with pyobjc-framework-quartz python scripts/capture_connection_manager.py editor   docs/assets/connection-manager/editor.png
    uv run --with pyobjc-framework-quartz python scripts/capture_connection_manager.py tls-acl  docs/assets/connection-manager/tls-acl.png
    uv run --with pyobjc-framework-quartz python scripts/capture_connection_manager.py sentinel docs/assets/connection-manager/sentinel.png

States:

* ``editor``   — "Add Redis Connection" dialog, Standalone fields filled,
  *Test Connection* pressed against the live server, green status showing.
* ``tls-acl``  — TLS group enabled with CA/client-cert/client-key paths and
  hostname verification on, plus ACL username and masked password.
* ``sentinel`` — Topology switched to Sentinel: sentinel endpoints, service
  name, and the Sentinel-node ACL fields visible.

Nothing is saved to disk by the dialog itself (caller-owned persistence);
the live server is only PINGed.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)

HOST, PORT = "127.0.0.1", 6399


# ---------------------------------------------------------------------------
# Window-surface capture helpers (macOS / Quartz) — same approach as
# scripts/capture_key_browser.py.
# ---------------------------------------------------------------------------

def own_windows():
    import Quartz

    wins = Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionAll, 0) or []
    return [w for w in wins if w.get("kCGWindowOwnerPID") == os.getpid()]


def shoot(win_id: int, out: str, attempts: int = 6) -> None:
    # The per-window capture occasionally fails right after the window is
    # first listed ("could not create image from window"); retry briefly.
    for _ in range(attempts):
        if subprocess.run(
                ["screencapture", "-x", "-l", str(win_id), out]).returncode == 0:
            return
        time.sleep(0.5)
    raise RuntimeError(f"screencapture -l {win_id} failed after {attempts} attempts")


def pump(root, n: int = 30) -> None:
    for _ in range(n):
        root.update()
        time.sleep(0.01)


def capture_main_window(out: str, timeout_s: float = 6.0) -> dict:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        mains = [w for w in own_windows()
                 if (w.get("kCGWindowLayer") or 0) == 0 and str(w.get("kCGWindowName") or "")]
        if mains:
            shoot(mains[0]["kCGWindowNumber"], out)
            return dict(mains[0].get("kCGWindowBounds") or {})
        time.sleep(0.25)
    raise RuntimeError("no capturable window appeared in time")


# ---------------------------------------------------------------------------
# Dialog helpers
# ---------------------------------------------------------------------------

def set_field(dialog, field: str, value: str) -> None:
    entry = dialog.entries[field]
    entry.configure(state="normal")
    entry.delete(0, "end")
    entry.insert(0, value)


def live_ping(profile) -> bool:
    """Host-app on_test hook: real PING against the profile's server."""
    import redis

    kwargs = {
        "host": profile.host, "port": profile.port, "db": profile.db,
        "socket_connect_timeout": 3, "decode_responses": True,
    }
    auth = {"username": profile.username or None}
    auth["password"] = profile.password or None  # avoid literal secret-looking source
    client = redis.Redis(**kwargs, **auth)
    return client.ping()


def run_state(state: str, out: str) -> int:
    import redis as _redis

    if not _redis.Redis(host=HOST, port=PORT).ping():  # precondition check
        print(f"throwaway redis not reachable at {HOST}:{PORT}", file=sys.stderr)
        return 3

    import tkinter as tk

    from src.connection.ui.dialog import ConnectionEditorDialog

    root = tk.Tk()
    root.withdraw()  # the dialog is the capturable window
    dialog = ConnectionEditorDialog(root, on_test=live_ping)
    dialog.deiconify()
    pump(root)

    # sensible demo identity in every shot
    set_field(dialog, "name", "local-demo")
    set_field(dialog, "host", HOST)
    set_field(dialog, "port", str(PORT))

    if state == "editor":
        dialog.test_button.invoke()  # live PING -> green status label
        pump(root)
    elif state == "tls-acl":
        dialog.checks["tls_enabled"].invoke()  # enables path rows + hostname check
        set_field(dialog, "username", "explorer")
        set_field(dialog, "password", "s3cr3t-pass")  # rendered masked (show=*)
        set_field(dialog, "tls_ca_certs", "/etc/ssl/certs/redis-ca.pem")
        set_field(dialog, "tls_certfile", "/etc/ssl/clients/explorer-cert.pem")
        set_field(dialog, "tls_keyfile", "/etc/ssl/clients/explorer-key.pem")
        pump(root)
    elif state == "sentinel":
        dialog.topology_box.set("Sentinel")
        dialog._topology_selected()
        set_field(dialog, "sentinel_endpoints", "10.0.0.1:26379, 10.0.0.2:26379")
        set_field(dialog, "sentinel_service_name", "mymaster")
        set_field(dialog, "sentinel_username", "sentinel-ro")
        set_field(dialog, "sentinel_password", "sentinel-pass")
        set_field(dialog, "username", "appuser")
        pump(root)
    else:
        print(f"unknown state {state!r} (expected editor|tls-acl|sentinel)", file=sys.stderr)
        return 2

    print(json.dumps(capture_main_window(out)))
    root.destroy()
    return 0


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    return run_state(argv[1], argv[2])


if __name__ == "__main__":
    sys.exit(main(sys.argv))
