"""Capture real theme-switching screenshots for docs/assets/theme-switching/.

Runs the shipped application (``src.main.RedisExplorerApp`` over the live
M9 wiring: ``ThemeManager`` + ``build_theme_menu``) against a throwaway
Redis seeded with the same 42-key demo dataset as the Key Browser chapter,
drives theme switching exactly as the menu callbacks do, and captures the
actual window surfaces via macOS ``screencapture``.

States (argument 1):

* ``light`` / ``dark`` — full application window in that theme, Keys tab
  populated, connected to the demo server (status bar shows the theme).
  Captured per-window with ``screencapture -l`` (composited surface, clean
  app-only pixels).
* ``menu`` — light theme, the real ``View`` cascade posted open (Light/Dark
  radios + "Switch Theme" command) and the menu shown together with the app
  window by one full-screen capture cropped around both.

Prerequisites (macOS):

* repo dependencies plus Quartz (pillow ships with the repo deps)::

      uv run --with pyobjc-framework-quartz ...

* a throwaway redis-server on 127.0.0.1:6399 (the script FLUSHES db 0)::

      redis-server --port 6399 --bind 127.0.0.1 --save '' --appendonly no --daemonize yes

Usage — run from the repository root::

    uv run --with pyobjc-framework-quartz python scripts/capture_theme_switching.py light docs/assets/theme-switching/light-theme.png
    timeout 30 uv run --with pyobjc-framework-quartz python scripts/capture_theme_switching.py dark  docs/assets/theme-switching/dark-theme.png
    timeout 45 uv run --with pyobjc-framework-quartz python scripts/capture_theme_switching.py menu  docs/assets/theme-switching/view-menu-open-light.png

``light``/``dark`` exit on their own.  ``menu`` cannot: posting a Tk cascade
on aqua enters the native menu-tracking loop and never returns, so the
process is built as a child (``--menu-child``), captured from this parent
loop, and SIGKILLed once the shot exists — the menu itself is real pixels of
the real posted menu.

Isolation: theme persistence is pointed at ``settings.json`` inside the
system temp dir through the documented ``theme_manager.SETTINGS_PATH`` test
override, so the capture never writes to the repository's settings file.
The connection profile for the demo server is passed straight to
``RedisExplorerApp._connect`` — the exact call the Connections tab's Connect
button makes — so nothing is added to the user's connections.json.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)

HOST, PORT = "127.0.0.1", 6399
SCRATCH_SETTINGS = os.path.join(
    os.environ.get("TMPDIR", "/tmp"), "redis_explorer_theme_capture"
)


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
    return [w for w in wins if w.get("kCGWindowOwnerPID") == pid]


def own_main_window():
    mains = [
        w for w in pid_windows(os.getpid())
        if (w.get("kCGWindowLayer") or 0) == 0 and str(w.get("kCGWindowName") or "")
    ]
    return mains[0] if mains else None


def shoot(win_id: int, out: str, attempts: int = 6) -> None:
    # The per-window capture occasionally fails right after the window is
    # first listed ("could not create image from window"); retry briefly.
    for _ in range(attempts):
        if subprocess.run(
                ["screencapture", "-x", "-l", str(win_id), out]).returncode == 0:
            return
        time.sleep(0.5)
    raise RuntimeError(f"screencapture -l {win_id} failed after {attempts} attempts")


def pump(root, n: int = 40) -> None:
    for _ in range(n):
        root.update()
        time.sleep(0.01)


# ---------------------------------------------------------------------------
# Application fixture — the real product window over the demo server.
# ---------------------------------------------------------------------------

def build_app():
    """Seed, point persistence at scratch settings, build + connect the app."""
    seed()
    import tkinter as tk

    from src.connection.topology import ConnectionConfig
    from src.main import RedisExplorerApp
    from src.visualization import theme_manager

    # Documented test seam: keep capture persistence out of repo settings.json.
    os.makedirs(SCRATCH_SETTINGS, exist_ok=True)
    theme_manager.SETTINGS_PATH = os.path.join(SCRATCH_SETTINGS, "settings.json")

    root = tk.Tk()
    root.geometry("1060x660+250+140")
    app = RedisExplorerApp(root)
    pump(root)
    # Same call the Connections tab's Connect button makes after selection.
    app._connect(ConnectionConfig(name="demo-local", host=HOST, port=PORT))
    pump(root, 80)  # let the browser session populate the key tree
    tree = getattr(app, "key_tree", None)
    if tree is not None and tree.tree.get_children():
        first = tree.tree.get_children()[0]
        tree.tree.selection_set(first)
        tree.tree.focus(first)
        pump(root, 10)
    return root, app


# ---------------------------------------------------------------------------
# light / dark states — per-window capture of the live app surface.
# ---------------------------------------------------------------------------

def run_theme_state(theme: str, out: str) -> int:
    root, app = build_app()
    if app.theme_menu.current_theme() != theme:
        app.toggle_theme()  # exactly what the "Switch Theme" menu item runs
        pump(root)
    main = None
    deadline = time.time() + 6
    while main is None and time.time() < deadline:
        main = own_main_window()
        if main is None:
            pump(root, 5)
    if main is None:
        print("no capturable window appeared", file=sys.stderr)
        return 3
    pump(root, 20)
    shoot(main["kCGWindowNumber"], out)
    print(f"captured {theme} theme -> {out}")
    root.destroy()
    return 0


# ---------------------------------------------------------------------------
# menu state — post the real View cascade; parent captures + reaps the child.
# ---------------------------------------------------------------------------

def run_menu_child(out: str) -> int:
    """Build the app, activate it, post the View menu open, and block here."""
    root, app = build_app()
    main = None
    deadline = time.time() + 6
    while main is None and time.time() < deadline:
        main = own_main_window()
        if main is None:
            pump(root, 5)
    if main is None:
        return 3
    bounds = main.get("kCGWindowBounds") or {}
    try:  # frontmost so the real menu bar belongs to us while posted
        from AppKit import NSApplication

        NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
    except Exception:  # noqa: BLE001 - best-effort activation
        pass
    pump(root, 20)
    x = int(bounds.get("X", 250)) + 140
    y = int(bounds.get("Y", 140)) - 4  # hug the window top edge, under the menu bar
    app.theme_menu.menu.tk_popup(x, max(y, 4))  # blocks in native tracking loop
    return 0


def run_menu_parent(out: str) -> int:
    """Compose the open-menu shot from real per-window surfaces.

    A framebuffer grab (``screencapture`` without ``-l``) only returns the
    desktop while the display is locked, so this builds the screenshot from
    genuine per-window captures at their true on-screen coordinates: the
    app window and the posted native menu (aqua menu popups are real
    ``kCGWindowLayer != 0`` windows of the child process).
    """
    # Deterministic starting state: fresh light theme for the shot.
    os.makedirs(SCRATCH_SETTINGS, exist_ok=True)
    with open(os.path.join(SCRATCH_SETTINGS, "settings.json"), "w", encoding="utf-8") as fh:
        fh.write('{"theme": "light"}\n')

    child = subprocess.Popen(
        [sys.executable, os.path.abspath(__file__), "--menu-child", out])
    try:
        main_win = _wait_for_named_window(child.pid, timeout=15)
        if main_win is None:
            print("child app window never appeared", file=sys.stderr)
            return 3
        popup = _wait_for_menu_popup(child.pid, after_id=main_win["kCGWindowNumber"], timeout=12)
        if popup is None:
            print("posted menu never appeared in the window list", file=sys.stderr)
            return 4
        time.sleep(0.8)  # let the menu finish painting

        import tempfile

        tmp_dir = tempfile.mkdtemp(prefix="theme_capture_")
        main_tmp = os.path.join(tmp_dir, "main.png")
        menu_tmp = os.path.join(tmp_dir, "menu.png")
        shoot(main_win["kCGWindowNumber"], main_tmp)  # works mid-tracking
        shoot(popup["kCGWindowNumber"], menu_tmp)
        _composite_menu_shot(main_win, main_tmp, popup, menu_tmp, out)
        print(f"captured open View menu -> {out}")
        return 0
    finally:
        if child.poll() is None:
            os.kill(child.pid, signal.SIGKILL)
            child.wait(timeout=5)


def _wait_for_named_window(pid: int, timeout: float):
    deadline = time.time() + timeout
    while time.time() < deadline:
        mains = [w for w in pid_windows(pid)
                 if (w.get("kCGWindowLayer") or 0) == 0
                 and str(w.get("kCGWindowName") or "")
                 and (w.get("kCGWindowBounds") or {}).get("Width")]
        if mains:
            return mains[0]
        time.sleep(0.25)
    return None


def _wait_for_menu_popup(pid: int, after_id: int, timeout: float):
    """First non-menu-bar, non-main window layer (popups track at layer 101)."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        cands = [w for w in pid_windows(pid)
                 if (w.get("kCGWindowLayer") or 0) == 101
                 and (w.get("kCGWindowBounds") or {}).get("Width", 0) >= 150]
        if cands:
            return max(cands, key=lambda w: w["kCGWindowBounds"]["Width"] * w["kCGWindowBounds"]["Height"])
        time.sleep(0.25)
    return None


def _composite_menu_shot(main_win, main_tmp: str, popup, menu_tmp: str, out: str) -> None:
    """Paste the real menu surface over the real app window at true coords."""
    from PIL import Image

    main_img = Image.open(main_tmp).convert("RGBA")
    menu_img = Image.open(menu_tmp).convert("RGBA")
    mb = main_win["kCGWindowBounds"]
    pb = popup["kCGWindowBounds"]
    # Captures include the window shadow; CGWindow bounds exclude part of it.
    pad_x = max((main_img.width - int(mb["Width"])) // 2, 0)
    pad_y = max((main_img.height - int(mb["Height"])) // 2, 0)

    def frame(win_bounds, img):
        b = win_bounds
        return (int(b["X"]) - pad_x, int(b["Y"]) - pad_y,
                int(b["X"]) - pad_x + img.width, int(b["Y"]) - pad_y + img.height)

    mf = frame(mb, main_img)
    pf = frame(pb, menu_img)
    x0, y0 = min(mf[0], pf[0]), min(mf[1], pf[1])
    x1, y1 = max(mf[2], pf[2]), max(mf[3], pf[3])
    canvas = Image.new("RGBA", (x1 - x0, y1 - y0))
    canvas.paste(main_img, (mf[0] - x0, mf[1] - y0), main_img)
    canvas.paste(menu_img, (pf[0] - x0, pf[1] - y0), menu_img)  # menu on top, as drawn
    box = canvas.getbbox()
    canvas.crop(box).save(out)


# ---------------------------------------------------------------------------

def main(argv: list[str]) -> int:
    if len(argv) == 3 and argv[1] == "--menu-child":
        return run_menu_child(argv[2])
    if len(argv) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    state, out = argv[1], argv[2]
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    if state in ("light", "dark"):
        return run_theme_state(state, out)
    if state == "menu":
        return run_menu_parent(out)
    print(f"unknown state {state!r} (expected light|dark|menu)", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
