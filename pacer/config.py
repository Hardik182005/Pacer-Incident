"""Runtime configuration for the VOIZ campaign pacer.

Values mirror the production config for Lender A's collections campaign
(lender name anonymised). Override via sim/run_campaign.py CLI flags.
"""
from dataclasses import dataclass, field
from datetime import time


@dataclass
class PacerConfig:
    # --- capacity ---
    max_concurrency: int = 40          # SIP channels licensed on the trunk. Enforced trunk-wide
                                       # through the store (all processes), and per process by SlotPool.
    workers: int = 40                  # dispatcher coroutines
    scheduler_replicas: int = 2        # HA: two pacer pods run the scheduler loop

    # --- scheduler ---
    scheduler_tick_s: int = 60         # sim seconds between scheduler ticks
    batch_size: int = 200              # borrowers fetched per tick
    queue_high_watermark: int = 300    # stop claiming above this many queued (claimed, not started) rows

    # --- dialing ---
    dial_timeout_s: int = 600          # hard cap on a single call (setup + conversation)

    # --- compliance (RBI Fair Practices Code / recovery-agent norms) ---
    window_start: time = time(8, 0)
    window_end: time = time(19, 0)     # exclusive: a start at 19:00:00 is out of window
    start_cutoff_margin_s: int = 60    # no new starts in the last minute (check-to-vendor latency)
    max_attempts_per_day: int = 3

    # --- retry ---
    retry_base_minutes: int = 30
    rate_limited_retry_s: tuple = (20, 90)   # jittered delay after a definitive 429 (not placed)

    # --- leases (crash/restart recovery) ---
    queued_lease_s: int = 1800         # a claimed-but-unstarted row returns to pending after this
    call_lease_grace_s: int = 120      # in-progress lease = dial_timeout_s + grace
    quarantine_timeouts: bool = False  # hold timed-out calls for CDR review instead of retrying; set
                                       # True if the vendor can connect a call it never answered

    # --- vendor start-rate admission (shared through the store) ---
    vendor_start_limit: int = 30       # vendor contract: 30 starts per rolling 60 s per trunk
    vendor_start_window_s: int = 60
    admission_headroom_starts: int = 2  # admit at most limit - headroom per padded window
    admission_window_pad_s: float = 5.0  # covers timestamp skew between our admit and the vendor CDR
    trunk_id: str = "trunk-1"

    lender_id: str = "LENDER_A"
    extra: dict = field(default_factory=dict)
