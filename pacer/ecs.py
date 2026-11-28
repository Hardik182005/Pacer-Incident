"""ECS task scale-in protection through the ECS agent endpoint.

While a task has calls in flight it asks ECS not to pick it for scale-in or
deployment replacement, so a scale-in never cuts a live conversation. The
protection expires on its own (ExpiresInMinutes), so a crashed task cannot pin
itself forever. Outside ECS (ECS_AGENT_URI unset) every method is a no-op.

PUT $ECS_AGENT_URI/task-protection/v1/state
    {"ProtectionEnabled": true, "ExpiresInMinutes": 15}
"""
import json
import logging
import os
import time
import urllib.request
from typing import Optional

log = logging.getLogger("pacer.ecs")


class TaskProtection:
    def __init__(self, agent_uri: Optional[str] = None, expires_min: int = 15, refresh_s: float = 300.0):
        self.agent_uri = agent_uri if agent_uri is not None else os.getenv("ECS_AGENT_URI", "")
        self.expires_min = expires_min
        self.refresh_s = refresh_s
        self.state: Optional[bool] = None
        self._last_put = 0.0

    @property
    def enabled(self) -> bool:
        return bool(self.agent_uri)

    def _put(self, on: bool) -> bool:
        body = {"ProtectionEnabled": on}
        if on:
            body["ExpiresInMinutes"] = self.expires_min
        req = urllib.request.Request(
            self.agent_uri.rstrip("/") + "/task-protection/v1/state",
            data=json.dumps(body).encode(), method="PUT", headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=2) as resp:
                return 200 <= resp.status < 300
        except Exception as e:  # noqa: BLE001 - protection is best effort; never fail a call over it
            log.warning("task protection update failed type=%s", type(e).__name__)
            return False

    def want(self, on: bool, now: Optional[float] = None) -> bool:
        """Set protection if it changed, or refresh it before it expires. Returns True if a PUT was made."""
        if not self.enabled:
            return False
        now = time.monotonic() if now is None else now
        if on == self.state and not (on and now - self._last_put >= self.refresh_s):
            return False
        if self._put(on):
            self.state = on
            self._last_put = now
        return True
