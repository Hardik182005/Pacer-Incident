"""INC-2411: calls at 19:20 and 19:41 IST. The window check compared hours only, end-inclusive."""
from datetime import datetime, timedelta, timezone

import pytest

from pacer.clock import IST
from pacer.compliance import within_calling_window
from pacer.config import PacerConfig

cfg = PacerConfig()


def at(h, m=0, s=0):
    return datetime(2026, 11, 24, h, m, s, tzinfo=IST)


@pytest.mark.parametrize("t", [at(19, 0), at(19, 20), at(19, 41), at(19, 59, 59), at(7, 59, 59)])
def test_outside_window_is_blocked(t):
    assert not within_calling_window(t, cfg)


@pytest.mark.parametrize("t", [at(8, 0), at(12, 0), at(18, 59, 59)])
def test_inside_window_is_allowed(t):
    assert within_calling_window(t, cfg)


def test_window_is_evaluated_in_ist_not_host_or_utc():
    # 13:50 UTC == 19:20 IST: must be blocked regardless of the datetime's own zone.
    assert not within_calling_window(datetime(2026, 11, 24, 13, 50, tzinfo=timezone.utc), cfg)
    # 04:00 UTC == 09:30 IST: allowed.
    assert within_calling_window(datetime(2026, 11, 24, 4, 0, tzinfo=timezone.utc), cfg)


def test_start_cutoff_margin_stops_new_starts_before_window_end():
    from pacer.compliance import may_start_call, next_window_start
    assert may_start_call(at(18, 58, 59), cfg)
    assert not may_start_call(at(18, 59, 0), cfg)          # default 60 s margin
    strict = PacerConfig(start_cutoff_margin_s=cfg.dial_timeout_s)  # "call must end by 19:00" reading
    assert not may_start_call(at(18, 50, 1), strict)
    assert next_window_start(at(19, 30), cfg) == at(8, 0) + timedelta(days=1)
    assert next_window_start(at(7, 0), cfg) == at(8, 0)


def test_naive_datetime_is_rejected():
    from pacer.compliance import may_start_call
    with pytest.raises(ValueError):
        may_start_call(datetime(2026, 11, 24, 10, 0), cfg)
