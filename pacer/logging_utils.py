"""Logging setup with PII redaction.

Service code logs opaque borrower ids only. The redacting formatter is a second
line of defence: it masks Indian mobile numbers (with or without +91/0 prefix,
spaced or hyphenated), email addresses, credentials in connection strings
(scheme://user:pass@host), Bearer tokens and key=value secrets in the fully
formatted record, including exception text, before any handler writes it.
Every masked record is counted (LogRedactions): a non-zero count means some
code path logged something it should not have, which is worth finding.
"""
import logging
import os
import re
import sys
from typing import Optional

_DSN_CREDS = re.compile(r"\b([A-Za-z][A-Za-z0-9+.-]*://)[^\s/@]+@")
_BEARER = re.compile(r"(?i)\b(Bearer\s+)[A-Za-z0-9._~+/=-]+")
_KV_SECRET = re.compile(r"(?i)\b(password|passwd|secret|api[_-]?key|token)(\s*[:=]\s*)[^\s,;)'\"]+")
_PHONE = re.compile(r"(?<!\d)(?:\+?91[\s-]?|0)?[6-9](?:[\s-]?\d){9}(?!\d)")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

redactions = 0          # records changed by redact(); exported as the LogRedactions metric


def redact(text: str) -> str:
    global redactions
    out = _DSN_CREDS.sub(r"\1<credentials>@", text)      # before _EMAIL: user:pass@host looks like one
    out = _BEARER.sub(r"\1<redacted>", out)
    out = _KV_SECRET.sub(r"\1\2<redacted>", out)
    out = _EMAIL.sub("<email>", _PHONE.sub("<phone>", out))
    if out != text:
        redactions += 1
    return out


class RedactingFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


def setup_logging(path: Optional[str] = "logs/pacer.log", stdout: bool = False) -> logging.Logger:
    """File handler for the simulator report (truncated per run); stdout for containers (awslogs)."""
    logger = logging.getLogger("pacer")
    logger.handlers.clear()
    logger.setLevel(logging.INFO)
    fmt = RedactingFormatter("%(levelname)s %(name)s %(message)s")
    if path:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        fh = logging.FileHandler(path, mode="w")
        fh.setFormatter(fmt)
        logger.addHandler(fh)
    if stdout:
        sh = logging.StreamHandler(sys.stdout)
        sh.setFormatter(fmt)
        logger.addHandler(sh)
    logger.propagate = False
    return logger
