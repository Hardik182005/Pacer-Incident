"""Logging setup with PII redaction.

Service code logs opaque borrower ids only. The redacting formatter is a second
line of defence: it masks Indian mobile numbers (with or without +91/0 prefix)
in the fully formatted record, including exception text, before any handler
writes it.
"""
import logging
import os
import re
import sys
from typing import Optional

_PHONE = re.compile(r"(?<!\d)(?:\+?91[\s-]?|0)?[6-9]\d{9}(?!\d)")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


def redact(text: str) -> str:
    return _EMAIL.sub("<email>", _PHONE.sub("<phone>", text))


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
