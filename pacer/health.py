"""Container health check: `python -m pacer.health` exits 0 if healthy, 1 if not.

The service writes a heartbeat file from its event loop. Unhealthy means:
  * no heartbeat, or one older than HEALTH_MAX_AGE_S: the loop is wedged or the
    process died;
  * work is waiting or in flight but nothing has progressed for HEALTH_STALL_S.
    Every call is bounded by dial_timeout_s, so this means the pacer is stuck,
    as it was during INC-2411 when leaked slots left the queue full and idle.
The original health check was `exit 0`, so a stalled pacer stayed "healthy".
"""
import json
import os
import sys
import time
from typing import Optional, Tuple

DEFAULT_PATH = "/tmp/pacer-heartbeat.json"


def check(path: str, max_age_s: float = 60.0, stall_s: float = 780.0,
          now: Optional[float] = None) -> Tuple[bool, str]:
    now = time.time() if now is None else now
    try:
        with open(path, encoding="utf-8") as f:
            hb = json.load(f)
    except (OSError, ValueError):
        return False, "no readable heartbeat"
    age = now - float(hb.get("ts", 0))
    if age > max_age_s:
        return False, f"heartbeat stale ({age:.0f}s)"
    busy = hb.get("in_flight", 0) > 0 or hb.get("local_queue", 0) > 0
    idle_for = now - float(hb.get("last_progress", hb.get("ts", 0)))
    if busy and idle_for > stall_s:
        return False, f"no progress for {idle_for:.0f}s with work pending"
    return True, "ok"


def main() -> int:
    ok, reason = check(
        os.getenv("HEARTBEAT_PATH", DEFAULT_PATH),
        max_age_s=float(os.getenv("HEALTH_MAX_AGE_S", "60")),
        stall_s=float(os.getenv("HEALTH_STALL_S", "780")),
    )
    print(reason)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
