"""Capture real Key Browser screenshots for docs/assets/key-browser/.

Renders the shipped component (``src.key_browser.ui.KeyBrowserTreeView`` +
``KeyBrowserSession``) over a live throwaway Redis seeded with the 42-key
demo dataset used by the user-guide walkthrough, then captures the actual
Tk window surfaces via macOS ``screencapture -l`` (per-window capture reads
the composited surface directly — it works even while the console is on the
login/lock screen, where full-screen and ``-R`` region captures return black
or fail outright).

Prerequisites (macOS):
  * repo dependencies (Tk 8.6+/9 for python, redis-py) plus Quartz::
      uv run --with pyobjc-framework-quartz ...
  * a throwaway redis-server on 127.0.0.1:6399 (the script FLUSHES db 0)::
      redis-server --port 6399 --bind 127.0.0.1 --save '' --appendonly no --daemonize yes

Usage — run from the repository root::

    uv run --with pyobjc-framework-quartz python scripts/capture_key_browser.py tree   docs/assets/key-browser/tree.png
    uv run --with pyobjc-framework-quartz python scripts/capture_key_browser.py search docs/assets/key-browser/search.png
    timeout 30 uv run --with pyobjc-framework-quartz python scripts/capture_key_browser.py delete docs/assets/key-browser/delete-confirm.png

The ``tree`` and ``search`` states exit on their own after capturing.
``delete`` opens the real modal confirmation dialog (the shot must include
it); the dialog never dismisses itself, so wrap the command in ``timeout`` —
capture happens a moment after the dialog appears and the process is then
reaped; the key is NOT deleted (nothing is confirmed).

How it works: each state seeds the dataset, builds the window, drives the
component exactly as a user would (select ``user:1:name`` / apply the
``cache:*`` glob click Delete Selected), waits for the window to be listed
by ``CGWindowListCopyWindowInfo``, and runs ``screencapture -x -l <id>`` on
it.  For ``delete`` a second process (``--helper``, same file) polls until
the dialog's window shows up and captures the main window with the dialog
composited in.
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
# Demo dataset — the exact 42 keys the Key Browser chapter walks through.
# ---------------------------------------------------------------------------

def build_dataset() -> dict[str, tuple[str, int | None]]:
    keys: dict[str, tuple[str, int | None]] = {
        # cache:* — the glob-search demo set (exactly 6 matching keys)
        "cache:a7": ("string", 90),
        "cache:b7": ("string", 90),
        "cache:homepage": ("string", 3600),
        "cache:flags:maintenance": ("hash", None),
        "cache:metrics:latest": ("string", 45),
        "cache:session:87": ("string", 1200),
    }
    for n in range(1, 5):
        keys[f"user:{n}"] = ("hash", 3600 + n)          # key that is also a prefix
        keys[f"user:{n}:name"] = ("string", None)
        keys[f"user:{n}:email"] = ("string", None)
    keys["user:5:name"] = ("string", None)
    keys["user:5:email"] = ("string", None)
    keys["session:87:token"] = ("string", 86400)
    keys["session:102:token"] = ("string", 43200)
    keys["session:103:cart"] = ("hash", 7200)
    keys["session:104:cart"] = ("hash", None)
    keys["app:config"] = ("hash", None)
    keys["app:rate:limit"] = ("string", 900)
    keys["queue:jobs:pending"] = ("list", None)
    keys["queue:jobs:processing"] = ("list", None)
    keys["queue:workers"] = ("set", None)
    keys["feature:dark-mode"] = ("string", None)
    for d in range(1, 7):  # analytics rollups pad the set to exactly 42 keys
        keys[f"analytics:rollup:2026-11-{d:02d}"] = ("hash", None)
        keys[f"analytics:top:{d}"] = ("zset", None)
    assert len(keys) == 42, f"dataset must be exactly 42 keys, got {len(keys)}"
    return keys


def seed() -> None:
    import redis

    client = redis.Redis(host=HOST, port=PORT, decode_responses=True)
    client.flushdb()
    for key, (typ, ttl) in build_dataset().items():
        if typ == "string":
            client.set(key, "demo")
        elif typ == "hash":
            client.hset(key, mapping={"field": "value"})
        elif typ == "list":
            client.rpush(key, "a", "b")
        elif typ == "set":
            client.sadd(key, "a", "b")
        elif typ == "zset":
            client.zadd(key, {"a": 1})
        if ttl is not None:
            client.expire(key, ttl)
    assert client.dbsize() == 42


# ---------------------------------------------------------------------------
# Window-surface capture helpers (macOS / Quartz)
# ---------------------------------------------------------------------------

def own_windows():
    import Quartz

    wins = Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionAll, 0) or []
    return [w for w in wins if w.get("kCGWindowOwnerPID") == os.getpid()]


def pid_windows(pid: int):
    import Quartz

    wins = Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionAll, 0) or []
    return [
        w for w in wins
        if w.get("kCGWindowOwnerPID") == pid and (w.get("kCGWindowLayer") or 0) == 0
    ]


def shoot(win_id: int, out: str, attempts: int = 6) -> None:
    # The per-window capture occasionally fails right after the window is
    # first listed ("could not create image from window"); retry briefly.
    for i in range(attempts):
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
# --helper mode: capture main + dialog once the modal exists (separate
# process, because delete_selected() blocks in the modal event loop).
# ---------------------------------------------------------------------------

def run_helper(target_pid: int, main_out: str) -> int:
    deadline = time.time() + 8
    while time.time() < deadline:
        ws = pid_windows(target_pid)
        named = [w for w in ws if str(w.get("kCGWindowName") or "")]
        dialogs = [w for w in ws if w not in named]
        if named and dialogs:
            time.sleep(0.6)  # let the dialog finish painting
            shoot(named[0]["kCGWindowNumber"], main_out)  # includes composited dialog
            return 0
        time.sleep(0.2)
    print("helper: no dialog window appeared", file=sys.stderr)
    return 3


# ---------------------------------------------------------------------------
# States
# ---------------------------------------------------------------------------

def run_state(state: str, out: str) -> int:
    seed()
    import tkinter as tk

    from src.key_browser import KeyBrowser
    from src.key_browser.ui import KeyBrowserSession
    from src.key_browser.ui.tree_view import KeyBrowserTreeView

    root = tk.Tk()
    root.title("Redis Explorer \u2014 Key Browser")
    root.geometry("1000x620+250+140")
    root.resizable(False, False)
    session = KeyBrowserSession(include_metadata=True)
    view = KeyBrowserTreeView(root, session=session, dark=False)
    view.pack(fill="both", expand=True)
    session.attach(KeyBrowser.connect(HOST, PORT))
    pump(root)

    if state == "tree":
        view.tree.selection_set("user:1:name")
        view.tree.focus("user:1:name")
        view.tree.see("user:1:name")
        pump(root)
        print(json.dumps(capture_main_window(out)))
        root.destroy()
        return 0
    if state == "search":
        view.set_query("cache:*")
        view.mode_combo.set("glob")
        view.apply_search()
        pump(root)
        print(json.dumps(capture_main_window(out)))
        root.destroy()
        return 0
    if state == "delete":
        helper = subprocess.Popen(
            [sys.executable, os.path.abspath(__file__), "--helper",
             str(os.getpid()), out])
        view.tree.selection_set("user:1:name")
        view.tree.focus("user:1:name")
        pump(root)
        view.delete_selected()  # blocks in the modal; helper captures + we exit hard
        rc = helper.wait(timeout=20) if helper.poll() is None else helper.returncode
        os._exit(0 if rc == 0 else 1)
    print(f"unknown state {state!r} (expected tree|search|delete)", file=sys.stderr)
    return 2


def main(argv: list[str]) -> int:
    if len(argv) >= 4 and argv[1] == "--helper":
        return run_helper(int(argv[2]), argv[3])
    if len(argv) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    return run_state(argv[1], argv[2])


if __name__ == "__main__":
    sys.exit(main(sys.argv))
