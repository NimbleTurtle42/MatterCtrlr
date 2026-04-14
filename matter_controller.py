"""
matter_controller.py — Backend for MatterCtrlr
Communicates with matter_bridge.js (Node.js / matter.js) via a persistent
subprocess using JSON over stdin/stdout.

All public functions are blocking (run them in a thread from Flet).
"""
import sys
import io
import json
import subprocess
import threading
import colorsys
from pathlib import Path

# Rule: UTF-8 on Windows
if sys.platform == "win32":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
_BASE        = Path(__file__).resolve().parent
DEVICES_FILE = _BASE / "devices.json"
BRIDGE_JS    = _BASE / "matter_bridge.js"
_NODE_NAMES  = ["node", "node.exe"]          # searched on PATH


# ---------------------------------------------------------------------------
# Node.js detection
# ---------------------------------------------------------------------------

def _find_node() -> str | None:
    """Return the node executable path or None if not found."""
    import shutil
    for name in _NODE_NAMES:
        path = shutil.which(name)
        if path:
            return path
    return None


def node_available() -> bool:
    return _find_node() is not None


def bridge_available() -> bool:
    """True when both node and matter_bridge.js are present."""
    return BRIDGE_JS.is_file() and node_available()


def npm_modules_installed() -> bool:
    """Check that node_modules/@matter exists (npm install was run)."""
    return (_BASE / "node_modules" / "@matter").is_dir()


# ---------------------------------------------------------------------------
# Persistent bridge process
# ---------------------------------------------------------------------------

class _Bridge:
    """Manages a persistent node matter_bridge.js subprocess."""

    def __init__(self):
        self._proc: subprocess.Popen | None = None
        self._lock = threading.Lock()
        self._stderr_thread: threading.Thread | None = None

    def _drain_stderr(self):
        """Read stderr continuously so the pipe buffer never fills up."""
        import logging
        log = logging.getLogger("matterctrlr.bridge")
        try:
            for line in self._proc.stderr:
                line = line.rstrip()
                if line:
                    log.debug("[bridge] %s", line)
        except Exception:
            pass

    def start(self) -> tuple[bool, str]:
        """Start the bridge process. Returns (ok, error_message)."""
        if self._proc and self._proc.poll() is None:
            return True, ""   # already running
        node = _find_node()
        if not node:
            return False, (
                "Node.js introuvable. Téléchargez-le sur https://nodejs.org "
                "puis relancez l'application."
            )
        if not BRIDGE_JS.is_file():
            return False, f"matter_bridge.js introuvable dans {_BASE}"
        if not npm_modules_installed():
            return False, (
                "Dépendances Node.js manquantes. Ouvrez un terminal dans "
                f"{_BASE} et exécutez : npm install"
            )
        try:
            self._proc = subprocess.Popen(
                [node, str(BRIDGE_JS)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                cwd=str(_BASE),
            )
            # Drain stderr in background so the pipe buffer never fills up.
            # matter.js logs go to stderr; without this the bridge blocks after ~4 KB.
            self._stderr_thread = threading.Thread(
                target=self._drain_stderr, daemon=True
            )
            self._stderr_thread.start()
            # Ping to confirm it started
            resp = self._send({"cmd": "ping"})
            if resp.get("ok"):
                return True, ""
            return False, resp.get("error", "Bridge did not respond to ping.")
        except Exception as exc:
            return False, f"Impossible de démarrer le bridge : {exc}"

    def _send(self, cmd: dict, timeout: int = 30) -> dict:
        """Send one JSON command and receive one JSON response."""
        with self._lock:
            if not self._proc or self._proc.poll() is not None:
                return {"ok": False, "error": "Bridge non démarré."}
            try:
                line = json.dumps(cmd) + "\n"
                self._proc.stdin.write(line)
                self._proc.stdin.flush()

                import select, os
                # Windows-safe readline with timeout via thread
                result = {}
                event  = threading.Event()

                def _read():
                    try:
                        # Skip blank lines (e.g. stray newlines before the logger
                        # redirect is in effect) and read until a non-empty line.
                        while True:
                            output = self._proc.stdout.readline()
                            if output == "":   # EOF — process exited
                                result["data"] = output
                                break
                            if output.strip():
                                result["data"] = output
                                break
                    except Exception as e:
                        result["err"] = str(e)
                    finally:
                        event.set()

                t = threading.Thread(target=_read, daemon=True)
                t.start()
                if not event.wait(timeout):
                    return {"ok": False, "error": "Délai dépassé (bridge)."}
                if "err" in result:
                    return {"ok": False, "error": result["err"]}
                raw = result.get("data", "").strip()
                if not raw:
                    return {"ok": False, "error": "Le bridge n'a pas répondu (processus terminé ?)."}
                try:
                    return json.loads(raw)
                except json.JSONDecodeError:
                    return {"ok": False, "error": f"Réponse non-JSON du bridge : {raw[:120]}"}
            except Exception as exc:
                return {"ok": False, "error": str(exc)}

    def send(self, cmd: dict, timeout: int = 30) -> tuple[bool, str]:
        """
        High-level helper: start bridge if needed, send command.
        Returns (success, message).
        """
        ok_start, err = self.start()
        if not ok_start:
            return False, err
        resp = self._send(cmd, timeout)
        msg  = resp.get("message") or resp.get("error", "")
        return resp.get("ok", False), msg

    def stop(self):
        if self._proc:
            try:
                self._proc.stdin.close()
                self._proc.wait(timeout=5)
            except Exception:
                self._proc.kill()
            self._proc = None


# Singleton bridge
_bridge = _Bridge()


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def commission(name: str, pairing_code: str) -> tuple[bool, str, int | None]:
    """
    Commission a device using a Smart+-generated pairing code.
    Returns (success, message, node_id_or_None).
    """
    ok, msg = _bridge.send(
        {"cmd": "commission", "name": name, "pairing_code": pairing_code},
        timeout=195,  # discovery + PASE + commissioning on WiFi can take 2–3 min
    )
    if ok:
        # node_id is also persisted in devices.json by the bridge
        devices = load_devices()
        node_id = next(
            (d["node_id"] for d in devices if d["name"] == name), None
        )
        return True, msg, node_id
    return False, msg, None


def send_on_off(node_id: int, on: bool) -> tuple[bool, str]:
    return _bridge.send({"cmd": "on_off", "node_id": node_id, "on": on})


def send_brightness(node_id: int, value: int) -> tuple[bool, str]:
    return _bridge.send({"cmd": "brightness", "node_id": node_id, "value": int(value)})


def send_color_temp(node_id: int, mireds: int) -> tuple[bool, str]:
    """Set color temperature. mireds range: 154 (6500 K cool) – 370 (2700 K warm)."""
    return _bridge.send({"cmd": "color_temp", "node_id": node_id, "mireds": mireds})


def send_color(node_id: int, hue_0_360: float, sat_0_100: float) -> tuple[bool, str]:
    return _bridge.send({
        "cmd": "color",
        "node_id": node_id,
        "hue": round(hue_0_360, 2),
        "sat": round(sat_0_100, 2),
    })


def delete_device(node_id: int) -> tuple[bool, str]:
    """
    Remove a device from local storage and clean up the Matter node.
    Also sends delete_node to the bridge so it erases the ClientNode storage
    when this is the last reference.  devices.json cleanup is done here.
    """
    ok, msg = _bridge.send({"cmd": "delete_node", "node_id": node_id}, timeout=30)
    # Remove from devices.json regardless of bridge result
    devices = load_devices()
    devices = [d for d in devices if d.get("node_id") != node_id]
    save_devices(devices)
    return ok, msg


def send_color_hex(node_id: int, hex_color: str) -> tuple[bool, str]:
    h, s = hex_to_hue_sat(hex_color)
    return send_color(node_id, h, s)


# ---------------------------------------------------------------------------
# Color conversion
# ---------------------------------------------------------------------------

def hex_to_hue_sat(hex_color: str) -> tuple[float, float]:
    """Convert a CSS hex color / named color to (hue_0_360, sat_0_100)."""
    named = {
        "white": "#FFFFFF", "cyan": "#00FFFF", "amber": "#FFBF00",
        "yellow": "#FFFF00", "red": "#FF0000", "green": "#4CAF50",
        "blue": "#2196F3", "purple": "#9C27B0",
    }
    hex_color = named.get(hex_color.lower(), hex_color)
    hex_color = hex_color.lstrip("#")
    try:
        r, g, b = (int(hex_color[i:i+2], 16) / 255.0 for i in (0, 2, 4))
        h, s, _ = colorsys.rgb_to_hsv(r, g, b)
        return h * 360, s * 100
    except Exception:
        return 0.0, 0.0


def warm_up() -> tuple[bool, str]:
    """Start the bridge proactively so mDNS is already active before commissioning."""
    return _bridge.start()


# ---------------------------------------------------------------------------
# Persistence helpers  (also written by the bridge; Python reads them)
# ---------------------------------------------------------------------------

def load_devices() -> list[dict]:
    if not DEVICES_FILE.is_file():
        return []
    try:
        return json.loads(DEVICES_FILE.read_text(encoding="utf-8"))
    except Exception:
        return []


def save_devices(devices: list[dict]) -> None:
    DEVICES_FILE.write_text(
        json.dumps(devices, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


def update_device_field(node_id: int, **kwargs) -> None:
    """Update specific fields on a stored device and re-save."""
    devices = load_devices()
    for d in devices:
        if d.get("node_id") == node_id:
            d.update(kwargs)
    save_devices(devices)


# ---------------------------------------------------------------------------
# Status helpers used by UI
# ---------------------------------------------------------------------------

def get_status() -> dict:
    """
    Return a summary of backend readiness for the UI badge.
    { node_ok, npm_ok, bridge_ready, detail }
    """
    node_ok   = node_available()
    npm_ok    = npm_modules_installed()
    bridge_rdy = node_ok and npm_ok and BRIDGE_JS.is_file()
    if bridge_rdy:
        detail = "matter.js prêt"
    elif not node_ok:
        detail = "Node.js manquant — nodejs.org"
    elif not BRIDGE_JS.is_file():
        detail = "matter_bridge.js introuvable"
    else:
        detail = "npm install requis"
    return {"node_ok": node_ok, "npm_ok": npm_ok, "bridge_ready": bridge_rdy, "detail": detail}
