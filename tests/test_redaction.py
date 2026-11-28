"""The log formatter masks PII and credentials that reach a log line by accident (e.g. in a traceback)."""
import logging

from pacer import logging_utils
from pacer.logging_utils import RedactingFormatter, redact

# Synthetic values only.
DSN = "postgresql://pacer_app:SynthPass99@db.internal:5432/pacer"


def test_masks_phone_numbers_in_common_indian_formats():
    for raw in ("9876543210", "+919876543210", "+91 98765 43210", "098765-43210", "+91-98765-43210"):
        assert "<phone>" in redact(f"callee {raw} busy") and "43210" not in redact(f"callee {raw} busy"), raw


def test_masks_credentials_tokens_and_emails():
    out = redact(f"connect failed {DSN} auth=Bearer abc.def-123 api_key=SynthKey99 mail a.b@example.com")
    for secret in ("SynthPass99", "pacer_app:", "abc.def-123", "SynthKey99", "a.b@example.com"):
        assert secret not in out
    assert "postgresql://<credentials>@db.internal:5432/pacer" in out


def test_leaves_ordinary_service_lines_alone_and_counts_masked_records():
    line = "call ended borrower=4213 attempt=2 outcome=no_answer at 2026-11-28T10:15:00+05:30"
    before = logging_utils.redactions
    assert redact(line) == line
    assert logging_utils.redactions == before
    redact("callee 9876543210")
    assert logging_utils.redactions == before + 1


def test_exception_text_is_redacted_by_the_formatter():
    try:
        raise ConnectionError(f"could not reach {DSN}")
    except ConnectionError:
        import sys
        record = logging.LogRecord("pacer", logging.ERROR, __file__, 1, "worker crashed", None, sys.exc_info())
    out = RedactingFormatter("%(message)s").format(record)
    assert "SynthPass99" not in out and "<credentials>" in out
