"""
schedule_runner.py — Circadian light schedule for MatterCtrlr.

Runs a background thread that wakes every 60 s, interpolates the current
color temperature and brightness from a list of time-based waypoints, and
pushes the values to all commissioned devices.

schedule.json format:
{
  "enabled": true,
  "apply_on_startup": true,
  "turn_off_on_shutdown": true,
  "waypoints": [
    { "time": "07:00", "color_temp": 154, "brightness": 100 },
    ...
  ]
}
"""

import json
import logging
import threading
from datetime import datetime
from pathlib import Path

log = logging.getLogger("matterctrlr.schedule")

_BASE         = Path(__file__).resolve().parent
SCHEDULE_FILE = _BASE / "schedule.json"

DEFAULT_SCHEDULE: dict = {
    "enabled": False,
    "apply_on_startup": True,
    "turn_off_on_shutdown": True,
    "waypoints": [
        {"time": "07:00", "color_temp": 154, "brightness": 100},
        {"time": "12:00", "color_temp": 187, "brightness": 100},
        {"time": "17:00", "color_temp": 260, "brightness": 80},
        {"time": "21:00", "color_temp": 333, "brightness": 50},
        {"time": "00:00", "color_temp": 370, "brightness": 25},
    ],
}


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------

def load_schedule() -> dict:
    try:
        if SCHEDULE_FILE.is_file():
            return json.loads(SCHEDULE_FILE.read_text(encoding="utf-8"))
    except Exception:
        pass
    return dict(DEFAULT_SCHEDULE)


def save_schedule(s: dict) -> None:
    SCHEDULE_FILE.write_text(
        json.dumps(s, indent=2, ensure_ascii=False), encoding="utf-8"
    )


# ---------------------------------------------------------------------------
# Interpolation
# ---------------------------------------------------------------------------

def _to_min(t: str) -> int:
    """'HH:MM' → minutes since midnight (0-1439)."""
    h, m = t.split(":")
    return int(h) * 60 + int(m)


def interpolate(waypoints: list, now_min: int | None = None) -> tuple[int, int]:
    """
    Return (color_temp_mireds, brightness_pct) for the current time by
    linearly interpolating between the two surrounding waypoints.
    Wraps correctly across midnight.
    """
    if not waypoints:
        return 262, 80

    if now_min is None:
        dt = datetime.now()
        now_min = dt.hour * 60 + dt.minute

    pts = sorted(waypoints, key=lambda w: _to_min(w["time"]))
    n   = len(pts)

    if n == 1:
        return pts[0]["color_temp"], pts[0]["brightness"]

    times = [_to_min(p["time"]) for p in pts]

    # Find prev_i: latest waypoint whose time ≤ now_min
    prev_i = n - 1  # default: last (current time is before first waypoint)
    for i, t in enumerate(times):
        if t <= now_min:
            prev_i = i

    next_i = (prev_i + 1) % n
    t_prev = times[prev_i]
    t_next = times[next_i]

    # Expand the interval to handle midnight wraparound
    if t_next <= t_prev:          # e.g. prev=23:00, next=07:00
        t_next += 1440
    now_adj = now_min
    if now_adj < t_prev:          # e.g. now=01:00, prev=23:00
        now_adj += 1440

    span = t_next - t_prev
    frac = max(0.0, min(1.0, (now_adj - t_prev) / span)) if span else 0.0

    prev = pts[prev_i]
    nxt  = pts[next_i]
    ct = round(prev["color_temp"] + frac * (nxt["color_temp"] - prev["color_temp"]))
    br = round(prev["brightness"]  + frac * (nxt["brightness"]  - prev["brightness"]))
    return ct, br


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------

class ScheduleRunner:
    """Background thread that applies the circadian schedule every minute."""

    # Minimum change to bother sending a command (avoids spamming the bulb)
    _CT_THRESHOLD = 5   # Mireds
    _BR_THRESHOLD = 2   # %

    def __init__(self):
        self._thread: threading.Thread | None = None
        self._stop   = threading.Event()
        self._last_ct: int | None = None
        self._last_br: int | None = None

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name="schedule-runner", daemon=True
        )
        self._thread.start()
        log.info("Schedule runner started")

    def stop(self):
        self._stop.set()

    def apply_now(self, force: bool = False) -> tuple[int, int] | None:
        """
        Calculate and push current schedule values to all devices.
        Returns (ct, br) that was applied, or None if schedule is disabled.
        force=True bypasses change-threshold checks.
        """
        import matter_controller as mc

        schedule  = load_schedule()
        if not schedule.get("enabled"):
            return None
        waypoints = schedule.get("waypoints", [])
        if not waypoints:
            return None

        ct, br = interpolate(waypoints)
        ct_changed = force or (self._last_ct is None) or abs(ct - self._last_ct) >= self._CT_THRESHOLD
        br_changed = force or (self._last_br is None) or abs(br - self._last_br) >= self._BR_THRESHOLD

        if not ct_changed and not br_changed:
            return ct, br

        devices = mc.load_devices()
        for dev in devices:
            nid = dev["node_id"]
            try:
                if ct_changed:
                    mc.send_color_temp(nid, ct)
                if br_changed:
                    mc.send_brightness(nid, br)
                mc.update_device_field(nid, color_temp=ct, brightness=br)
            except Exception as e:
                log.warning("Schedule push error for node %s: %s", nid, e)

        self._last_ct = ct
        self._last_br = br
        kelvin = round(1_000_000 / ct)
        log.info("Schedule applied: %d K (%d Mireds), %d%% brightness", kelvin, ct, br)
        return ct, br

    def _run(self):
        # Short initial delay so the bridge has time to start
        self._stop.wait(12)
        while not self._stop.is_set():
            try:
                self.apply_now()
            except Exception as e:
                log.warning("Schedule runner error: %s", e)
            self._stop.wait(60)


# Module-level singleton
_runner = ScheduleRunner()


def get_runner() -> ScheduleRunner:
    return _runner
