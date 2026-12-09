"""Capture real Export/Import screenshots for docs/assets/export-import/.

Renders the shipped M8 component (``KeySelectionDialog`` from
``src.command_runner.ui.export_import_ui``) over a live throwaway Redis
seeded with the 42-key demo dataset used by the user-guide walkthrough,
then captures the actual Tk window surfaces via macOS ``screencapture -l``
(per-window capture reads the composited surface directly — it works even
while the console is on the login/lock screen).

States (argument 1):

* ``select``  — the key-selection dialog with the ``cache:`` filter applied
  and two keys checked (the ☑/☐ checklist state a user sees mid-selection).
* ``confirm`` — the real import preview confirmation (``messagebox.askyesno``
  with ``ImportPreview.summary_text()``); the dialog never dismisses itself,
  so wrap the command in ``timeout`` — a helper process (``--helper``, same
  file) captures the alert once it appears and the parent is reaped.

Prerequisites (macOS):
  * repo dependencies (Tk 8.6+/9 for python, redis-py) plus Quartz::

      uv run --with pyobjc-framework-quartz ...

  * a throwaway redis-server on 127.0.0.1:6399 (the script FLUSHES db 0)::

      redis-server --port 6399 --bind 127.0.0.1 --save '' --appendonly no --daemonize yes

Usage — run from the repository root::

    uv run --with pyobjc-framework-quartz python scripts/capture_export_import.py select  docs/assets/export-import/select-keys.png
    timeout 30 uv run --with pyobjc-framework-quartz python scripts/capture_export_import.py confirm docs/assets/export-import/confirm-import.png

``select`` exits on its own after capturing.  ``confirm`` blocks in the
modal alert loop; the helper captures and the parent exits hard (nothing is
confirmed, nothing is written).

How it works: each state seeds the dataset, builds the real component,
drives it exactly as the shipped flows do, waits for the window to be
listed by ``CGWindowListCopyWindowInfo``, and runs ``screencapture -x -l
<id>`` on it.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)

HOST, PORT = "127.0.0.1", 6399


# ---------------------------------------------------------------------------
# Demo data — the same 42-key dataset the Key Browser chapter walks through.
# ---------------------------------------------------------------------------

def build_dataset() -> dict[str, tuple[str, int | None]]:
    from scripts.capture_key_browser import build_dataset as _shared

    return _shared()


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


def capture_named(out: str, title: str, timeout_s: float = 6.0) -> dict:
    """Capture this process's layer-0 window whose title matches *title*."""
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        matches = [w for w in pid_windows(os.getpid())
                   if str(w.get("kCGWindowName") or "") == title]
        if matches:
            shoot(matches[0]["kCGWindowNumber"], out)
            return dict(matches[0].get("kCGWindowBounds") or {})
        time.sleep(0.25)
    raise RuntimeError(f"no window titled {title!r} appeared in time")


# ---------------------------------------------------------------------------
# --helper mode: capture the modal alert once it exists (separate process,
# because messagebox.askyesno() blocks in the modal event loop).
# ---------------------------------------------------------------------------

def run_helper(target_pid: int, out: str) -> int:
    deadline = time.time() + 8
    while time.time() < deadline:
        ws = pid_windows(target_pid)
        unnamed = [w for w in ws if not str(w.get("kCGWindowName") or "")]
        if unnamed:
            time.sleep(0.6)  # let the alert finish painting
            shoot(unnamed[0]["kCGWindowNumber"], out)
            trim_black(out)  # the alert surface carries a black surround
            return 0
        time.sleep(0.2)
    print("helper: no alert window appeared", file=sys.stderr)
    return 3


def trim_black(path: str, threshold: int = 24, pad: int = 12) -> None:
    """Crop the near-black surround off a per-window alert capture."""
    from PIL import Image, ImageChops

    img = Image.open(path).convert("RGB")
    bg = Image.new("RGB", img.size, (0, 0, 0))
    diff = ImageChops.difference(img, bg)
    # Ignore near-black pixels so JPEG-ish noise around the border doesn't
    # pin the bounding box to the full frame.
    mask = diff.point(lambda p: 255 if p > threshold else 0)
    box = mask.getbbox()
    if box is None:
        return
    x0 = max(box[0] - pad, 0)
    y0 = max(box[1] - pad, 0)
    x1 = min(box[2] + pad, img.width)
    y1 = min(box[3] + pad, img.height)
    img.crop((x0, y0, x1, y1)).save(path)


# ---------------------------------------------------------------------------
# States
# ---------------------------------------------------------------------------

def run_state(state: str, out: str) -> int:
    seed()
    import tkinter as tk

    from src.command_runner.ui.export_import_ui import (
        ImportPreview,
        KeySelectionDialog,
    )

    if state == "select":
        root = tk.Tk()
        root.title("Redis Explorer — Export")
        root.geometry("1x1+0+0")  # minimal anchor; only the dialog is captured
        dialog = KeySelectionDialog(root, available=_available_keys())
        # Drive it exactly as a user would: filter, then check two rows.
        dialog.filter_var.set("cache:")
        dialog.refresh()
        dialog.model.toggle("cache:a7")
        dialog.model.toggle("cache:homepage")
        dialog.refresh()
        pump(root)
        capture_named(out, "Select keys to export")
        root.destroy()
        return 0

    if state == "confirm":
        # Real preview text from the shipped ImportPreview, real askyesno.
        # Neutral relative path (no personal home directory in the shot).
        preview = ImportPreview(
            path="redis-snapshot-20261204T093000Z.json",
            key_count=6,
            exported_at="2026-12-04T09:30:00+00:00",
        )
        from tkinter import messagebox

        root = tk.Tk()
        root.title("Redis Explorer — Import")
        root.geometry("1x1+0+0")
        root.withdraw()  # only the alert should be on screen
        pump(root, n=5)
        subprocess.Popen(
            [sys.executable, os.path.abspath(__file__), "--helper",
             str(os.getpid()), out])
        messagebox.askyesno("Confirm import", preview.summary_text(), parent=root)
        # Never reached in practice: the shot lands first, then we exit hard.
        os._exit(0)

    print(f"unknown state {state!r} (expected select|confirm)", file=sys.stderr)
    return 2


def _available_keys() -> list[str]:
    """Key list exactly as the shipped flow discovers it (SCAN over the DB)."""
    import redis

    client = redis.Redis(host=HOST, port=PORT, decode_responses=True)
    return [str(k) for k in client.scan_iter("*")]


def main(argv: list[str]) -> int:
    if len(argv) >= 4 and argv[1] == "--helper":
        return run_helper(int(argv[2]), argv[3])
    if len(argv) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    return run_state(argv[1], argv[2])


if __name__ == "__main__":
    sys.exit(main(sys.argv))