"""Borrower + call-attempt store.

Production uses Postgres (RDS). The simulator uses SQLite in-memory with an
artificial await on every call to model network round-trips to the DB.
Timestamps are stored as ISO-8601 strings, always normalised to IST so that
string comparison matches time order.

State machine for a borrower row (see REPORT.md):

    pending --claim_due--> queued --begin_dial--> in_progress --finish_dial--> pending | done | review
       ^                     |                       |
       +---- lease expiry ---+                       +--- lease expiry (reap_expired) ---> review

    review: the call's outcome is unknown and it may have connected; held until a late
    completion or CDR reconciliation settles it, never claimed for a redial.

Every transition out of `queued`/`in_progress` is conditional on the row's
`claim_seq` (a fencing token) so a stale queue delivery, a second scheduler
replica, or a worker that resumes after its lease expired cannot dial or
overwrite state.

Atomicity in this simulator: each transactional method below does one modelled
round trip (`await self._rt()`) and then runs all of its SQL with no further
`await`, so no other coroutine can interleave. The Postgres equivalent is one
transaction per method:
  * claim_due:   UPDATE borrowers SET status='queued', claim_seq=claim_seq+1, ...
                 WHERE id IN (SELECT id ... ORDER BY next_attempt_at, id
                              LIMIT $n FOR UPDATE SKIP LOCKED) RETURNING id, claim_seq
  * begin_dial:  SELECT ... FROM trunks WHERE id=$trunk FOR UPDATE (serialises admission per
                 trunk), count recent dial_starts and in-progress rows, then the fenced
                 UPDATE ... WHERE id=$id AND claim_seq=$seq AND status='queued'.
Use the database clock (now()) for lease and admission timestamps in production.
"""
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import List, Optional, Tuple

from .clock import IST, SimClock
from .compliance import may_start_call, next_window_start
from .retry import RETRYABLE, TERMINAL, next_attempt_at

DB_ROUNDTRIP_S = 0.02  # sim seconds per query (~20 ms)

SCHEMA = """
CREATE TABLE borrowers (
    id              INTEGER PRIMARY KEY,
    lender_id       TEXT NOT NULL,
    name            TEXT NOT NULL,
    phone           TEXT NOT NULL,
    amount_due      INTEGER NOT NULL,
    status          TEXT NOT NULL DEFAULT 'pending',   -- pending | queued | in_progress | review | done
    attempts        INTEGER NOT NULL DEFAULT 0,
    next_attempt_at TEXT NOT NULL,
    last_outcome    TEXT,
    claim_seq       INTEGER NOT NULL DEFAULT 0,        -- fencing token, bumped on every claim/reap
    lease_until     TEXT
);
CREATE INDEX borrowers_due ON borrowers (lender_id, status, next_attempt_at, id);
CREATE TABLE call_attempts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    borrower_id INTEGER NOT NULL,
    attempt_no  INTEGER NOT NULL,
    started_at  TEXT NOT NULL,
    ended_at    TEXT,
    outcome     TEXT,
    claim_seq   INTEGER
);
CREATE INDEX call_attempts_by_borrower ON call_attempts (borrower_id);
CREATE TABLE dial_starts (            -- admission ledger for the vendor's rolling start limit
    trunk_id   TEXT NOT NULL,
    started_at REAL NOT NULL          -- epoch seconds (sim time)
);
CREATE INDEX dial_starts_by_trunk ON dial_starts (trunk_id, started_at);
CREATE TABLE trunk_state (
    trunk_id       TEXT PRIMARY KEY,
    cooldown_until REAL NOT NULL DEFAULT 0
);
"""

UNKNOWN_OUTCOMES = {"timeout_unknown", "error_unknown", "lease_expired_unknown"}
# The call may have connected and the pacer lost the result (its owner died or the vendor call
# failed in an unexpected way), so the vendor may hold a PTP or refusal we never saw. These rows go
# to 'review' and are never redialled blindly: a late completion from the old owner settles them
# (finish_dial), otherwise CDR reconciliation must (a job this repo does not build). A plain dial
# timeout stays retryable unless cfg.quarantine_timeouts is set (see REPORT.md, risks).
QUARANTINED_OUTCOMES = {"error_unknown", "lease_expired_unknown"}


def _ts(dt: datetime) -> str:
    """Canonical timestamp text: aware, IST, ISO-8601 (string order == time order)."""
    if dt.tzinfo is None:
        raise ValueError("store timestamps must be timezone-aware")
    return dt.astimezone(IST).isoformat()


@dataclass
class Borrower:
    id: int
    lender_id: str
    name: str
    phone: str
    amount_due: int
    status: str
    attempts: int
    next_attempt_at: str
    last_outcome: Optional[str]
    claim_seq: int = 0
    lease_until: Optional[str] = None


@dataclass
class DialDecision:
    kind: str                     # dial | wait | stale | outside_window | capped
    borrower_id: int
    claim_seq: int = 0
    phone: str = ""
    attempt_no: int = 0
    attempt_id: int = 0
    wait_s: float = 0.0
    reason: str = ""


class Store:
    def __init__(self, clock: SimClock):
        self.clock = clock
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    async def _rt(self):
        await self.clock.sleep(DB_ROUNDTRIP_S)

    # ---- seeding -------------------------------------------------------
    def seed(self, rows: List[dict]) -> None:
        rows = [dict(r, next_attempt_at=_ts(datetime.fromisoformat(r["next_attempt_at"]))) for r in rows]
        self.db.executemany(
            "INSERT INTO borrowers (id, lender_id, name, phone, amount_due, next_attempt_at)"
            " VALUES (:id, :lender_id, :name, :phone, :amount_due, :next_attempt_at)",
            rows,
        )
        self.db.commit()

    # ---- reads ---------------------------------------------------------
    async def get(self, borrower_id: int) -> Borrower:
        await self._rt()
        row = self.db.execute("SELECT * FROM borrowers WHERE id = ?", (borrower_id,)).fetchone()
        return Borrower(**dict(row))

    async def fetch_due(self, now: datetime, max_attempts: int, limit: int) -> List[Borrower]:
        """Read-only view of due rows (no claim). Kept for tooling; the scheduler uses claim_due."""
        await self._rt()
        rows = self.db.execute(
            "SELECT * FROM borrowers WHERE status = 'pending' AND next_attempt_at <= ?"
            " AND attempts < ? ORDER BY next_attempt_at, id LIMIT ?",
            (_ts(now), max_attempts, limit),
        ).fetchall()
        return [Borrower(**dict(r)) for r in rows]

    def counts(self) -> dict:
        return {r[0]: r[1] for r in self.db.execute("SELECT status, count(*) FROM borrowers GROUP BY status")}

    async def due_backlog(self, now: datetime, cfg) -> int:
        """Claimable rows already due: the stall alarm compares this with dials started."""
        await self._rt()
        return self.db.execute(
            "SELECT count(*) FROM borrowers WHERE lender_id = ? AND status = 'pending' AND next_attempt_at <= ?"
            " AND attempts < ?", (cfg.lender_id, _ts(now), cfg.max_attempts_per_day)).fetchone()[0]

    # ---- scheduler: atomic claim ----------------------------------------
    async def claim_due(self, now: datetime, cfg) -> List[Tuple[int, int]]:
        """Claim due rows for the queue. Returns [(borrower_id, claim_seq)].

        Only this lender's `pending` rows that are due and under the attempt cap
        are claimed, and the lender's backlog of `queued` rows is capped at the
        watermark, so any number of scheduler replicas together keep the queue
        bounded and never enqueue the same borrower twice.
        """
        await self._rt()
        now = max(now, self.clock.now())      # transaction time, as in begin_dial
        queued = self.db.execute("SELECT count(*) FROM borrowers WHERE lender_id = ? AND status = 'queued'",
                                 (cfg.lender_id,)).fetchone()[0]
        limit = min(cfg.batch_size, cfg.queue_high_watermark - queued)
        if limit <= 0:
            return []
        lease = _ts(now + timedelta(seconds=cfg.queued_lease_s))
        ids = [r[0] for r in self.db.execute(
            "SELECT id FROM borrowers WHERE lender_id = ? AND status = 'pending' AND next_attempt_at <= ?"
            " AND attempts < ? ORDER BY next_attempt_at, id LIMIT ?",
            (cfg.lender_id, _ts(now), cfg.max_attempts_per_day, limit),
        )]
        claimed = []
        for bid in ids:
            cur = self.db.execute(
                "UPDATE borrowers SET status = 'queued', claim_seq = claim_seq + 1, lease_until = ?"
                " WHERE id = ? AND lender_id = ? AND status = 'pending'",
                (lease, bid, cfg.lender_id),
            )
            if cur.rowcount == 1:
                seq = self.db.execute("SELECT claim_seq FROM borrowers WHERE id = ?", (bid,)).fetchone()[0]
                claimed.append((bid, seq))
        self.db.commit()
        return claimed

    # ---- dispatcher: fenced start with admission --------------------------
    async def begin_dial(self, borrower_id: int, claim_seq: int, now: datetime, cfg) -> DialDecision:
        """Final eligibility check + trunk admission + attempt reservation, atomically."""
        await self._rt()
        # Decide on the clock at transaction time (Postgres: now()), not on the caller's earlier
        # reading, which a stalled event loop or network can make older than the 60 s start margin.
        # A caller's timestamp can only move the decision time forward (tests drive time that way).
        now = max(now, self.clock.now())
        row = self.db.execute(
            "SELECT lender_id, status, claim_seq, attempts, phone FROM borrowers WHERE id = ?", (borrower_id,)
        ).fetchone()
        if row is None or row["status"] != "queued" or row["claim_seq"] != claim_seq:
            return DialDecision("stale", borrower_id, claim_seq, reason=row["status"] if row else "missing")
        if row["lender_id"] != cfg.lender_id:          # tenant boundary: never dial another lender's borrower
            return DialDecision("stale", borrower_id, claim_seq, reason="wrong_lender")

        if not may_start_call(now, cfg):
            self.db.execute(
                "UPDATE borrowers SET status = 'pending', next_attempt_at = ?, lease_until = NULL,"
                " claim_seq = claim_seq + 1 WHERE id = ? AND claim_seq = ?",
                (_ts(next_window_start(now, cfg)), borrower_id, claim_seq),
            )
            self.db.commit()
            return DialDecision("outside_window", borrower_id, claim_seq)

        if row["attempts"] >= cfg.max_attempts_per_day:
            self.db.execute(
                "UPDATE borrowers SET status = 'done', last_outcome = 'attempt_cap', lease_until = NULL,"
                " claim_seq = claim_seq + 1 WHERE id = ? AND claim_seq = ?",
                (borrower_id, claim_seq),
            )
            self.db.commit()
            return DialDecision("capped", borrower_id, claim_seq)

        # Channel cap: this lender's in-progress rows are the channels in use on its trunk, across
        # all processes (one trunk per lender deployment; a second trunk needs a trunk column here).
        in_progress = self.db.execute("SELECT count(*) FROM borrowers WHERE status = 'in_progress'"
                                      " AND lender_id = ?", (cfg.lender_id,)).fetchone()[0]
        if in_progress >= cfg.max_concurrency:
            return DialDecision("wait", borrower_id, claim_seq, wait_s=5.0, reason="channels")

        # Vendor rolling start-rate: admit at most (limit - headroom) per (window + pad).
        t = now.timestamp()
        window = cfg.vendor_start_window_s + cfg.admission_window_pad_s
        self.db.execute("DELETE FROM dial_starts WHERE trunk_id = ? AND started_at <= ?",
                        (cfg.trunk_id, t - window))
        cooldown = self.db.execute("SELECT cooldown_until FROM trunk_state WHERE trunk_id = ?",
                                   (cfg.trunk_id,)).fetchone()
        if cooldown and cooldown[0] > t:
            return DialDecision("wait", borrower_id, claim_seq, wait_s=cooldown[0] - t, reason="cooldown")
        recent = self.db.execute(
            "SELECT count(*), min(started_at) FROM dial_starts WHERE trunk_id = ?", (cfg.trunk_id,)
        ).fetchone()
        if recent[0] >= cfg.vendor_start_limit - cfg.admission_headroom_starts:
            return DialDecision("wait", borrower_id, claim_seq,
                                wait_s=max(recent[1] + window - t, 0.5), reason="start_rate")

        self.db.execute("INSERT INTO dial_starts (trunk_id, started_at) VALUES (?, ?)", (cfg.trunk_id, t))
        lease = _ts(now + timedelta(seconds=cfg.dial_timeout_s + cfg.call_lease_grace_s))
        self.db.execute(
            "UPDATE borrowers SET status = 'in_progress', attempts = attempts + 1, lease_until = ?"
            " WHERE id = ? AND claim_seq = ? AND status = 'queued'",
            (lease, borrower_id, claim_seq),
        )
        attempt_no = row["attempts"] + 1
        cur = self.db.execute(
            "INSERT INTO call_attempts (borrower_id, attempt_no, started_at, claim_seq) VALUES (?, ?, ?, ?)",
            (borrower_id, attempt_no, _ts(now), claim_seq),
        )
        self.db.commit()
        return DialDecision("dial", borrower_id, claim_seq, phone=row["phone"],
                            attempt_no=attempt_no, attempt_id=cur.lastrowid)

    async def release_rate_limited(self, d: DialDecision, now: datetime, retry_at: datetime,
                                   cooldown_s: float, cfg) -> bool:
        """Vendor said 429: the call was NOT placed. Refund the attempt and back off."""
        await self._rt()
        self.db.execute("UPDATE call_attempts SET ended_at = ?, outcome = 'rate_limited_not_placed' WHERE id = ?",
                        (_ts(now), d.attempt_id))
        self.db.execute(
            "INSERT INTO trunk_state (trunk_id, cooldown_until) VALUES (?, ?)"
            " ON CONFLICT(trunk_id) DO UPDATE SET cooldown_until = max(cooldown_until, excluded.cooldown_until)",
            (cfg.trunk_id, now.timestamp() + cooldown_s),
        )
        cur = self.db.execute(
            "UPDATE borrowers SET status = 'pending', attempts = attempts - 1, next_attempt_at = ?,"
            " last_outcome = 'rate_limited', lease_until = NULL, claim_seq = claim_seq + 1"
            " WHERE id = ? AND claim_seq = ? AND status = 'in_progress'",
            (_ts(retry_at), d.borrower_id, d.claim_seq),
        )
        self.db.commit()
        return cur.rowcount == 1

    async def release_queued(self, borrower_id: int, claim_seq: int) -> bool:
        """Hand back a claim that was never started (graceful shutdown). No attempt was spent."""
        await self._rt()
        cur = self.db.execute(
            "UPDATE borrowers SET status = 'pending', lease_until = NULL, claim_seq = claim_seq + 1"
            " WHERE id = ? AND claim_seq = ? AND status = 'queued'", (borrower_id, claim_seq))
        self.db.commit()
        return cur.rowcount == 1

    async def finish_dial(self, d: DialDecision, now: datetime, outcome: str, cfg) -> bool:
        """Record the attempt and move the borrower on. Returns False if fenced out (stale owner)."""
        await self._rt()
        self.db.execute("UPDATE call_attempts SET ended_at = ?, outcome = ? WHERE id = ?",
                        (_ts(now), outcome, d.attempt_id))
        row = self.db.execute("SELECT status, claim_seq, attempts FROM borrowers WHERE id = ?",
                              (d.borrower_id,)).fetchone()
        if row["status"] != "in_progress" or row["claim_seq"] != d.claim_seq:
            # Fenced out: the lease was reaped while this call was still live (stalled owner).
            # The fence stops us overwriting newer state, but the borrower did answer: a promise
            # to pay or a refusal must still stop further dials. Bumping claim_seq also turns any
            # queued delivery stale. A call already live under a newer claim cannot be recalled;
            # its own finish_dial sees this attempt's terminal outcome below.
            if outcome in TERMINAL:
                self.db.execute(
                    "UPDATE borrowers SET status = 'done', last_outcome = ?, lease_until = NULL,"
                    " claim_seq = claim_seq + 1 WHERE id = ? AND status IN ('pending', 'queued', 'review')",
                    (outcome, d.borrower_id))
            elif row["status"] == "review" and outcome in RETRYABLE:
                # The result the reaper could not wait for. Nothing claims a review row, so no
                # newer attempt exists and this result settles it as a normal finish would have.
                if row["attempts"] < cfg.max_attempts_per_day:
                    self.db.execute(
                        "UPDATE borrowers SET status = 'pending', next_attempt_at = ?, last_outcome = ?,"
                        " claim_seq = claim_seq + 1 WHERE id = ? AND status = 'review'",
                        (_ts(next_attempt_at(now, row["attempts"], cfg)), outcome, d.borrower_id))
                else:
                    self.db.execute(
                        "UPDATE borrowers SET status = 'done', last_outcome = ?, claim_seq = claim_seq + 1"
                        " WHERE id = ? AND status = 'review'", (outcome, d.borrower_id))
            self.db.commit()
            return False
        if outcome not in TERMINAL:
            prior = self.db.execute(
                "SELECT outcome FROM call_attempts WHERE borrower_id = ? AND outcome IN (?, ?) LIMIT 1",
                (d.borrower_id, *sorted(TERMINAL))).fetchone()
            if prior is not None:          # a late terminal result from an earlier, reaped call
                outcome = prior[0]
        if outcome in QUARANTINED_OUTCOMES or (outcome == "timeout_unknown" and cfg.quarantine_timeouts):
            self.db.execute(
                "UPDATE borrowers SET status = 'review', last_outcome = ?, lease_until = NULL"
                " WHERE id = ? AND claim_seq = ?", (outcome, d.borrower_id, d.claim_seq))
            self.db.commit()
            return True
        retryable = outcome in RETRYABLE or outcome == "timeout_unknown"
        if outcome not in TERMINAL and retryable and row["attempts"] < cfg.max_attempts_per_day:
            self.db.execute(
                "UPDATE borrowers SET status = 'pending', next_attempt_at = ?, last_outcome = ?, lease_until = NULL"
                " WHERE id = ? AND claim_seq = ?",
                (_ts(next_attempt_at(now, row["attempts"], cfg)), outcome, d.borrower_id, d.claim_seq),
            )
        else:
            self.db.execute(
                "UPDATE borrowers SET status = 'done', last_outcome = ?, lease_until = NULL"
                " WHERE id = ? AND claim_seq = ?",
                (outcome, d.borrower_id, d.claim_seq),
            )
        self.db.commit()
        return True

    # ---- recovery --------------------------------------------------------
    async def reap_expired(self, now: datetime, cfg) -> dict:
        """Return rows whose owner vanished (crash, kill, stall) to the state machine.

        queued + expired:      nothing was dialled -> pending, same next_attempt_at.
        in_progress + expired: the call may have connected and we lost the result -> review
                               (attempt already counted), never redialled blindly.
        Bumping claim_seq fences out any late writer still holding the old token.
        """
        await self._rt()
        n = _ts(now)
        q = self.db.execute(
            "UPDATE borrowers SET status = 'pending', lease_until = NULL, claim_seq = claim_seq + 1"
            " WHERE lender_id = ? AND status = 'queued' AND lease_until < ?", (cfg.lender_id, n)).rowcount
        rows = self.db.execute(
            "SELECT id FROM borrowers WHERE lender_id = ? AND status = 'in_progress' AND lease_until < ?",
            (cfg.lender_id, n)).fetchall()
        for r in rows:
            self.db.execute(
                "UPDATE call_attempts SET ended_at = ?, outcome = 'lease_expired_unknown'"
                " WHERE borrower_id = ? AND ended_at IS NULL", (n, r["id"]))
            self.db.execute(
                "UPDATE borrowers SET status = 'review', last_outcome = 'lease_expired_unknown',"
                " lease_until = NULL, claim_seq = claim_seq + 1 WHERE id = ?", (r["id"],))
        self.db.commit()
        return {"queued": q, "in_progress": len(rows)}

    # ---- simple writes (tooling / tests) --------------------------------
    async def close(self, borrower_id: int, outcome: str) -> None:
        await self._rt()
        self.db.execute(
            "UPDATE borrowers SET status = 'done', last_outcome = ?, lease_until = NULL,"
            " claim_seq = claim_seq + 1 WHERE id = ?",
            (outcome, borrower_id),
        )
        self.db.commit()

    # ---- reporting (sync, used by sim only) ----------------------------
    def snapshot(self) -> List[dict]:
        return [dict(r) for r in self.db.execute("SELECT * FROM borrowers").fetchall()]

    def attempts_snapshot(self) -> List[dict]:
        return [dict(r) for r in self.db.execute("SELECT * FROM call_attempts").fetchall()]
