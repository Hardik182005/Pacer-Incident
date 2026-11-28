"""CloudWatch Embedded Metric Format (EMF) records written to stdout.

With the awslogs driver each stdout line becomes a log event, and CloudWatch
extracts EMF metrics from it, so the service needs no PutMetricData calls or
IAM permission for metrics. Records hold counts and gauges only, never borrower
fields.
"""
import json
import time
from typing import Dict, Optional, Tuple

NAMESPACE = "VOIZ/Pacer"


def emf_record(dimensions: Dict[str, str], metrics: Dict[str, Tuple[float, str]],
               ts_ms: Optional[int] = None, namespace: str = NAMESPACE) -> str:
    """One EMF JSON line. metrics maps name -> (value, unit)."""
    doc = {
        "_aws": {
            "Timestamp": int(ts_ms if ts_ms is not None else time.time() * 1000),
            "CloudWatchMetrics": [{
                "Namespace": namespace,
                "Dimensions": [sorted(dimensions)],
                "Metrics": [{"Name": k, "Unit": u} for k, (_, u) in sorted(metrics.items())],
            }],
        },
    }
    doc.update(dimensions)
    doc.update({k: v for k, (v, _) in metrics.items()})
    return json.dumps(doc, separators=(",", ":"))


# dispatcher/scheduler counter key -> EMF metric name (all Count)
COUNTERS = {
    "dial_started": "DialsStarted",
    "vendor_429": "Vendor429",
    "dial_timeout": "DialTimeouts",
    "fenced_late_completion": "FencedLateCompletions",
    "admission_wait_start_rate": "AdmissionWaitStartRate",
    "admission_wait_channels": "AdmissionWaitChannels",
    "outside_window": "BlockedOutsideWindow",
    "stale": "StaleDeliveries",
    "capped": "BlockedAttemptCap",
    "reaped_in_progress": "ReapedCallLeases",
    "reaped_queued": "ReapedQueueLeases",
    "log_redactions": "LogRedactions",
}
