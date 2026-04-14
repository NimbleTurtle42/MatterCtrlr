"""
tray.py — MatterCtrlr system-tray launcher.
Run with pythonw.exe (no console window).

Responsibilities:
- Start the Flask server (app.py) as a hidden subprocess.
- Show a tray icon: left-click opens the hub, right-click lists
  devices (with toggle) and a Quit option.
- Register a hidden Win32 window to receive WM_QUERYENDSESSION /
  WM_ENDSESSION so the bulb is turned off on Windows shutdown/reboot
  without blocking the shutdown sequence.
"""

import ctypes
import ctypes.wintypes
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

BASE = Path(__file__).resolve().parent

# ── Find the right python.exe inside our venv ──────────────────────────────────
def _python_exe() -> Path:
    """Return python.exe in the same venv that's running this script."""
    here = Path(sys.executable).resolve().parent
    p = here / "python.exe"
    return p if p.exists() else Path(sys.executable)


# ── Flask subprocess ───────────────────────────────────────────────────────────
CREATE_NO_WINDOW = 0x08000000
_flask_proc: "subprocess.Popen | None" = None


def start_flask():
    global _flask_proc
    # If Flask is already up (e.g. run.bat started it), don't spawn another one.
    try:
        urllib.request.urlopen("http://localhost:5000/", timeout=1)
        return
    except Exception:
        pass

    _flask_proc = subprocess.Popen(
        [str(_python_exe()), str(BASE / "app.py"), "--no-browser"],
        cwd=str(BASE),
        creationflags=CREATE_NO_WINDOW,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def stop_flask():
    if _flask_proc and _flask_proc.poll() is None:
        _flask_proc.terminate()
        try:
            _flask_proc.wait(timeout=4)
        except subprocess.TimeoutExpired:
            _flask_proc.kill()


def wait_for_flask(timeout: float = 30) -> bool:
    """Poll until the Flask server responds or the timeout expires."""
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            urllib.request.urlopen("http://localhost:5000/", timeout=1)
            return True
        except Exception:
            time.sleep(0.5)
    return False


# ── Lightweight API helpers ────────────────────────────────────────────────────
def _get(path: str, timeout: float = 2):
    with urllib.request.urlopen(f"http://localhost:5000{path}", timeout=timeout) as r:
        return json.loads(r.read())


def _post(path: str, body: dict, timeout: float = 3):
    req = urllib.request.Request(
        f"http://localhost:5000{path}",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def _fetch_devices():
    return _get("/api/devices").get("devices", [])


def _turn_off_all(timeout: float = 4):
    """Best-effort: turn off every device. Never raises."""
    try:
        devices = _fetch_devices()
        for d in devices:
            try:
                _post("/api/power", {"node_id": d["node_id"], "on": False},
                      timeout=timeout)
            except Exception:
                pass
    except Exception:
        pass


# ── Windows shutdown listener ──────────────────────────────────────────────────
# We create a hidden Win32 window whose WndProc handles WM_QUERYENDSESSION and
# WM_ENDSESSION.  This is the only reliable way to detect system shutdown from a
# windowless Python process.
#
# Design:
#   WM_QUERYENDSESSION → return 1 immediately (allow shutdown, do NOT block).
#                        Kick off cleanup in a daemon thread.
#   WM_ENDSESSION      → call cleanup synchronously (brief, ≤ timeout seconds).
#                        Windows will force-kill us if we take too long — that's fine.
# ---------------------------------------------------------------------------

_WNDPROC_TYPE = ctypes.WINFUNCTYPE(
    ctypes.c_long,
    ctypes.wintypes.HWND,
    ctypes.c_uint,
    ctypes.wintypes.WPARAM,
    ctypes.wintypes.LPARAM,
)


class _WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style",         ctypes.c_uint),
        ("lpfnWndProc",   _WNDPROC_TYPE),
        ("cbClsExtra",    ctypes.c_int),
        ("cbWndExtra",    ctypes.c_int),
        ("hInstance",     ctypes.wintypes.HINSTANCE),
        ("hIcon",         ctypes.wintypes.HICON),
        ("hCursor",       ctypes.wintypes.HANDLE),
        ("hbrBackground", ctypes.wintypes.HBRUSH),
        ("lpszMenuName",  ctypes.wintypes.LPCWSTR),
        ("lpszClassName", ctypes.wintypes.LPCWSTR),
    ]


class _MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd",    ctypes.wintypes.HWND),
        ("message", ctypes.c_uint),
        ("wParam",  ctypes.wintypes.WPARAM),
        ("lParam",  ctypes.wintypes.LPARAM),
        ("time",    ctypes.c_uint),
        ("pt",      ctypes.wintypes.POINT),
    ]


WM_QUERYENDSESSION = 0x0011
WM_ENDSESSION      = 0x0016

_shutdown_once = threading.Event()
_wndproc_ref   = None  # must survive garbage collection


def _on_shutdown():
    """Turn off all lights exactly once, regardless of how many times called."""
    if not _shutdown_once.is_set():
        _shutdown_once.set()
        _turn_off_all(timeout=4)


def _start_shutdown_listener():
    global _wndproc_ref

    user32    = ctypes.windll.user32
    kernel32  = ctypes.windll.kernel32
    hinstance = kernel32.GetModuleHandleW(None)

    def wnd_proc(hwnd, msg, wparam, lparam):
        if msg == WM_QUERYENDSESSION:
            # Start cleanup in background, return TRUE immediately so we never
            # appear in the "preventing shutdown" dialog.
            threading.Thread(target=_on_shutdown, daemon=True).start()
            return 1
        if msg == WM_ENDSESSION and wparam:
            # Confirmed shutdown — do final cleanup (blocks briefly).
            _on_shutdown()
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    # Keep the callback object alive for the lifetime of the process.
    _wndproc_ref = _WNDPROC_TYPE(wnd_proc)

    wc = _WNDCLASSW()
    wc.lpfnWndProc   = _wndproc_ref
    wc.hInstance     = hinstance
    wc.lpszClassName = "MatterCtrlrSL"
    user32.RegisterClassW(ctypes.byref(wc))
    user32.CreateWindowExW(
        0, "MatterCtrlrSL", "MatterCtrlr",
        0, 0, 0, 0, 0,
        None, None, hinstance, None,
    )

    def _loop():
        msg = _MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

    threading.Thread(target=_loop, daemon=True, name="shutdown-listener").start()


# ── Tray icon ──────────────────────────────────────────────────────────────────
import pystray                          # noqa: E402  (after stdlib imports)
from PIL import Image, ImageDraw        # noqa: E402


def _make_icon(size: int = 64) -> Image.Image:
    """Cyan dot on dark background — matches the UI palette."""
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d   = ImageDraw.Draw(img)
    m   = 2
    d.ellipse([m, m, size - m, size - m], fill=(11, 11, 15))    # dark bg
    p   = size // 5
    d.ellipse([p, p, size - p, size - p], fill=(0, 229, 255))   # cyan
    return img


def _open_browser(_icon=None, _item=None):
    webbrowser.open("http://localhost:5000")


def _toggle(node_id: int, turn_on: bool):
    """Fire-and-forget device toggle (runs in a daemon thread)."""
    threading.Thread(
        target=lambda: _post("/api/power", {"node_id": node_id, "on": turn_on}),
        daemon=True,
    ).start()


def _build_menu():
    """Called by pystray each time the context menu opens — always fresh."""
    try:
        devs = _fetch_devices()
        dev_items = tuple(
            pystray.MenuItem(
                f"{'◉' if d['on'] else '○'}  {d['name']}",
                # Capture by value with default args to avoid closure trap.
                lambda _item, nid=d["node_id"], on=d["on"]: _toggle(nid, not on),
            )
            for d in devs
        ) if devs else (pystray.MenuItem("(aucun appareil)", None, enabled=False),)
    except Exception:
        dev_items = (pystray.MenuItem("(serveur non prêt)", None, enabled=False),)

    return (
        pystray.MenuItem("Ouvrir Matter Hub", _open_browser, default=True),
        pystray.Menu.SEPARATOR,
        *dev_items,
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Quitter", _quit),
    )


def _quit(_icon=None, _item=None):
    _on_shutdown()          # turn off lights
    if _icon:
        _icon.stop()        # exit pystray loop
    stop_flask()            # terminate Flask subprocess
    os._exit(0)


# ── Entry point ────────────────────────────────────────────────────────────────
def main():
    start_flask()
    _start_shutdown_listener()

    icon = pystray.Icon(
        "MatterCtrlr",
        _make_icon(),
        title="Matter Hub — démarrage…",
        menu=pystray.Menu(_build_menu),
    )

    def _update_title():
        ok = wait_for_flask(timeout=30)
        icon.title = "Matter Hub" if ok else "Matter Hub (erreur de démarrage)"

    threading.Thread(target=_update_title, daemon=True).start()

    # icon.run() blocks until icon.stop() is called (from _quit or shutdown).
    icon.run()


if __name__ == "__main__":
    main()
