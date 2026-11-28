"""Compliance rules for outbound collections calls.

Policy implemented here (see REPORT.md section 5, "Assumed until confirmed"):
  * A call may only *start* inside [window_start, window_end) in IST.
    19:00:00 is outside. Minutes and seconds count, not just the hour.
  * New starts stop `start_cutoff_margin_s` before window_end so that the
    latency between our check and the vendor's CDR timestamp (API round trip,
    DB round trip, scheduling jitter) cannot push a start past 19:00.
    Setting the margin to dial_timeout_s gives the stricter "conversation must
    end by 19:00" reading; which reading applies is a lender-compliance call.
"""
from datetime import datetime, timedelta

from .clock import IST
from .config import PacerConfig


def _local(now: datetime) -> datetime:
    if now.tzinfo is None:
        raise ValueError("compliance checks need a timezone-aware datetime")
    return now.astimezone(IST)


def within_calling_window(now: datetime, cfg: PacerConfig) -> bool:
    """Borrowers may only be called between 08:00 and 19:00 IST (end exclusive)."""
    t = _local(now).time().replace(tzinfo=None)
    return cfg.window_start <= t < cfg.window_end


def may_start_call(now: datetime, cfg: PacerConfig) -> bool:
    """True if a new call may be started now, including the end-of-day cutoff margin."""
    local = _local(now)
    if not within_calling_window(local, cfg):
        return False
    end = datetime.combine(local.date(), cfg.window_end, tzinfo=IST)
    return local + timedelta(seconds=cfg.start_cutoff_margin_s) < end


def next_window_start(now: datetime, cfg: PacerConfig) -> datetime:
    """The next moment a call could legally start (today if before the window, else tomorrow)."""
    local = _local(now)
    start = datetime.combine(local.date(), cfg.window_start, tzinfo=IST)
    if local < start:
        return start
    return start + timedelta(days=1)


def attempts_remaining(attempts_today: int, cfg: PacerConfig) -> bool:
    return attempts_today < cfg.max_attempts_per_day
