"""
app.py — Matter Hub Controller (Flask local webapp)
Serves the UI at http://localhost:5000 and exposes a REST API
that matter_controller.py uses to talk to matter_bridge.js.
"""
import sys
import os
import json
import logging
import threading
import time
import webbrowser
from pathlib import Path
from flask import Flask, render_template, request, jsonify

import matter_controller as mc
import schedule_runner    as sr

# Flask / click on Windows needs this instead of a sys.stdout wrapper
os.environ.setdefault("PYTHONIOENCODING", "utf-8")

# ── Logging ─────────────────────────────────────────────────────────────────
logging.basicConfig(
    filename="app.log", filemode="a", level=logging.DEBUG,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S", encoding="utf-8",
)
log = logging.getLogger("matterctrlr")
log.info("=== Flask app start ===")

app = Flask(__name__)

_NO_BROWSER = "--no-browser" in sys.argv

# ── Helpers ──────────────────────────────────────────────────────────────────
def _ok(data=None):
    return jsonify({"ok": True, **(data or {})})

def _err(msg: str, code: int = 400):
    log.error("API error: %s", msg)
    return jsonify({"ok": False, "error": msg}), code


# ═══════════════════════════════════════════════════════════════════════
# Pages
# ═══════════════════════════════════════════════════════════════════════
@app.route("/")
def index():
    return render_template("index.html")


# ═══════════════════════════════════════════════════════════════════════
# API — Devices
# ═══════════════════════════════════════════════════════════════════════
@app.route("/api/devices")
def api_devices():
    return _ok({"devices": mc.load_devices(), "backend": mc.get_status()})

@app.route("/api/commission", methods=["POST"])
def api_commission():
    body = request.json or {}
    name = (body.get("name") or "").strip()
    code = (body.get("pairing_code") or "").strip()
    if not name or not code:
        return _err("name and pairing_code are required")
    ok, msg, node_id = mc.commission(name, code)
    if ok:
        return _ok({"message": msg, "node_id": node_id})
    return _err(msg)

@app.route("/api/rename", methods=["POST"])
def api_rename():
    body = request.json or {}
    nid  = body.get("node_id")
    name = (body.get("name") or "").strip()
    if nid is None or not name:
        return _err("node_id and name required")
    mc.update_device_field(int(nid), name=name)
    return _ok({"message": f"Renommé en {name}"})

@app.route("/api/delete", methods=["POST"])
def api_delete():
    body = request.json or {}
    nid  = body.get("node_id")
    if nid is None:
        return _err("node_id required")
    ok_d, msg = mc.delete_device(int(nid))
    if ok_d:
        return _ok({"message": msg})
    return _err(msg)


# ═══════════════════════════════════════════════════════════════════════
# API — Control
# ═══════════════════════════════════════════════════════════════════════
@app.route("/api/color_temp", methods=["POST"])
def api_color_temp():
    body   = request.json or {}
    nid    = body.get("node_id")
    mireds = body.get("mireds")
    if nid is None or mireds is None:
        return _err("node_id and mireds are required")
    ok, msg = mc.send_color_temp(int(nid), int(mireds))
    if ok:
        mc.update_device_field(int(nid), color_temp=int(mireds))
        return _ok({"message": msg})
    return _err(msg)

@app.route("/api/color", methods=["POST"])
def api_color():
    body  = request.json or {}
    nid   = body.get("node_id")
    color = body.get("color")
    if nid is None or not color:
        return _err("node_id and color are required")
    h, s = mc.hex_to_hue_sat(color)
    ok, msg = mc.send_color(int(nid), h, s)
    if ok:
        mc.update_device_field(int(nid), color=color, on=True)
        return _ok({"message": msg})
    return _err(msg)

@app.route("/api/power", methods=["POST"])
def api_power():
    body = request.json or {}
    node_id = body.get("node_id")
    on      = body.get("on")
    if node_id is None or on is None:
        return _err("node_id and on are required")
    ok, msg = mc.send_on_off(int(node_id), bool(on))
    if ok:
        mc.update_device_field(int(node_id), on=bool(on))
        return _ok({"message": msg})
    return _err(msg)

@app.route("/api/brightness", methods=["POST"])
def api_brightness():
    body  = request.json or {}
    nid   = body.get("node_id")
    value = body.get("value")
    if nid is None or value is None:
        return _err("node_id and value are required")
    ok, msg = mc.send_brightness(int(nid), int(value))
    if ok:
        mc.update_device_field(int(nid), brightness=int(value))
        return _ok({"message": msg})
    return _err(msg)


# ═══════════════════════════════════════════════════════════════════════
# API — Schedule
# ═══════════════════════════════════════════════════════════════════════
@app.route("/api/schedule")
def api_schedule_get():
    return _ok({"schedule": sr.load_schedule()})

@app.route("/api/schedule", methods=["POST"])
def api_schedule_set():
    body = request.json or {}
    if "schedule" not in body:
        return _err("schedule payload required")
    sched = body["schedule"]
    # Basic validation
    if not isinstance(sched.get("waypoints", []), list):
        return _err("waypoints must be a list")
    sr.save_schedule(sched)
    # Re-apply immediately if enabled
    if sched.get("enabled"):
        threading.Thread(
            target=lambda: sr.get_runner().apply_now(force=True),
            daemon=True
        ).start()
    log.info("Schedule saved (enabled=%s, %d waypoints)",
             sched.get("enabled"), len(sched.get("waypoints", [])))
    return _ok({"message": "Programme enregistré"})


# ═══════════════════════════════════════════════════════════════════════
# API — Windows startup shortcut
# ═══════════════════════════════════════════════════════════════════════
@app.route("/api/startup_status")
def api_startup_status():
    installed = _startup_vbs_path().exists()
    return _ok({"installed": installed})

@app.route("/api/install_startup", methods=["POST"])
def api_install_startup():
    try:
        vbs_path = _startup_vbs_path()
        tray_bat = Path(__file__).resolve().parent / "tray.bat"
        vbs_content = (
            'Set w = WScript.CreateObject("WScript.Shell")\n'
            f'w.Run "cmd /c ""{tray_bat}""", 0, False\n'
        )
        vbs_path.write_text(vbs_content, encoding="utf-8")
        log.info("Startup shortcut installed: %s", vbs_path)
        return _ok({"message": "Démarrage automatique activé"})
    except Exception as e:
        return _err(str(e))

@app.route("/api/uninstall_startup", methods=["POST"])
def api_uninstall_startup():
    try:
        vbs_path = _startup_vbs_path()
        if vbs_path.exists():
            vbs_path.unlink()
        log.info("Startup shortcut removed")
        return _ok({"message": "Démarrage automatique désactivé"})
    except Exception as e:
        return _err(str(e))

def _startup_vbs_path() -> Path:
    startup_dir = Path(os.environ.get("APPDATA", "")) / \
        "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
    return startup_dir / "MatterCtrlr.vbs"


# ═══════════════════════════════════════════════════════════════════════
# Startup / shutdown hooks
# ═══════════════════════════════════════════════════════════════════════
def _auto_startup():
    """Turn on devices and apply schedule when the app launches."""
    time.sleep(8)  # let the bridge finish initializing
    sched = sr.load_schedule()
    if not sched.get("apply_on_startup"):
        return
    devices = mc.load_devices()
    if not devices:
        return
    log.info("Auto-startup: turning on %d device(s)", len(devices))
    for dev in devices:
        try:
            ok, msg = mc.send_on_off(dev["node_id"], True)
            if ok:
                mc.update_device_field(dev["node_id"], on=True)
        except Exception as e:
            log.warning("Auto-startup on_off error: %s", e)
    time.sleep(1)
    if sched.get("enabled"):
        sr.get_runner().apply_now(force=True)


def _turn_off_all():
    """Send off to every device — called on exit."""
    sched = sr.load_schedule()
    if not sched.get("turn_off_on_shutdown"):
        return
    devices = mc.load_devices()
    log.info("Shutdown: turning off %d device(s)", len(devices))
    for dev in devices:
        try:
            mc.send_on_off(dev["node_id"], False)
        except Exception:
            pass


import atexit
atexit.register(_turn_off_all)

if sys.platform == "win32":
    import signal
    def _sigbreak(sig, frame):
        _turn_off_all()
        sys.exit(0)
    try:
        signal.signal(signal.SIGBREAK, _sigbreak)
    except Exception:
        pass


# ═══════════════════════════════════════════════════════════════════════
# Launch
# ═══════════════════════════════════════════════════════════════════════
if __name__ == "__main__":
    # Start the circadian schedule background thread
    sr.get_runner().start()

    # Auto-startup: turn on devices + apply schedule after bridge init
    threading.Thread(target=_auto_startup, daemon=True).start()

    # Open browser unless started with --no-browser (e.g. Windows autostart)
    if not _NO_BROWSER:
        def _open():
            time.sleep(1.2)
            webbrowser.open("http://localhost:5000")
        threading.Thread(target=_open, daemon=True).start()

    log.info("Serving on http://localhost:5000 (no-browser=%s)", _NO_BROWSER)
    app.run(host="127.0.0.1", port=5000, debug=False)
