"""Build the same synthetic checkout incident used in the design proof."""

import json
from dataclasses import dataclass
from datetime import datetime

from .model import Diagnostic, Event, EventKey, Incident, Severity, Source

TRACE = "64dfb59ec6a14016ac70d993f93dd80b"
OTHER_TRACE = "7348992ac9fd40fa91d665fa37b290db"
REQUEST = "req_7f9a2e1c"
ROWS = (
    ("09:58.110", "INFO", "gateway", "req_b42b7aba", "Health check returned 200", False),
    ("10:02.316", "INFO", "payments", "req_82b71506", "Payment completed for order ord_883991", False),
    ("10:06.008", "INFO", "worker", "req_f819a0ce", "Delivery queue resumed", False),
    ("10:10.233", "INFO", "gateway", REQUEST, "POST /api/payments accepted", True),
    ("10:10.251", "INFO", "payments", REQUEST, "Payment authorization started", True),
    ("10:10.403", "INFO", "payments", REQUEST, "Sent authorization request to upstream provider", True),
    ("10:11.704", "INFO", "worker", REQUEST, "Receipt queue heartbeat", False),
    ("10:12.903", "WARNING", "payments", REQUEST, "Upstream response delayed, attempt 1", True),
    ("10:13.011", "INFO", "worker", "req_00688f10", "Worker acknowledged pending receipt", False),
    ("10:13.118", "ERROR", "payments", REQUEST, "Upstream gateway timeout after 30s while processing payment ord_884211.", True),
    ("10:13.122", "ERROR", "gateway", REQUEST, "POST /api/payments returned 504", True),
    ("10:13.183", "WARNING", "payments", REQUEST, "Retry scheduled in 800 ms", True),
    ("10:13.792", "INFO", "gateway", "req_91d4b7e9", "POST /api/payments returned 200", False),
    ("10:14.001", "INFO", "worker", "req_c2b991c4", "Receipt delivered", False),
    ("10:14.161", "INFO", "payments", REQUEST, "Retry attempt 2 started", True),
    ("10:15.385", "INFO", "payments", REQUEST, "Authorization completed on retry", True),
    ("10:15.412", "INFO", "gateway", "req_5e11a7b9", "POST /api/payments returned 201", False),
    ("10:15.437", "INFO", "worker", "req_41429bd4", "Receipt queued for delivery", False),
    (None, "WARNING", "payments", REQUEST, "Retry metadata missing event timestamp", True),
    (None, "INFO", "worker", "req_c761a0bf", "Worker startup record has no usable time", False),
)


@dataclass(frozen=True, slots=True)
class Sample:
    incident: Incident
    captures: dict[str, bytes]

    def original(self, event: Event) -> str:
        start = event.key.byte_start
        return self.captures[event.key.alias][start : start + event.byte_length].decode("utf-8")


def checkout() -> Sample:
    aliases = ("gateway", "payments", "worker")
    captures: dict[str, bytes] = dict.fromkeys(aliases, b"")
    lines = dict.fromkeys(aliases, 0)
    events = []
    for time, level, alias, request, message, target in ROWS:
        stamp = f"2026-01-18T10:{time}000Z" if time else None
        assumed = time == "10:13.011"
        original = "2026-01-18T15:40:13.011" if assumed else stamp
        trace = None if alias == "worker" else (TRACE if target else OTHER_TRACE)
        if alias == "worker":
            raw = " | ".join((original or "", level, alias, f"request_id={request} {message}"))
        else:
            raw = json.dumps(dict(ts=original, level=level, service=alias, trace_id=trace,
                                  request_id=request, msg=message), separators=(",", ":"))
        span = (raw + "\n").encode("utf-8")
        lines[alias] += 1
        events.append(Event(EventKey(alias, len(captures[alias])), lines[alias], len(span),
                            datetime.fromisoformat(stamp) if stamp else None, original, Severity(level),
                            alias, message, trace, request,
                            "Assumed offset +05:30" if assumed else "Timestamp unavailable" if not stamp else ""))
        captures[alias] += span
    bad = Diagnostic(lines["worker"] + 1, len(captures["worker"]), "Expected four delimited fields.")
    captures["worker"] += b"Unframed worker record\n"
    sources = tuple(Source(alias, f"{alias}.log" if alias == "worker" else f"{alias}.jsonl",
                           "Delimited text" if alias == "worker" else "JSON Lines",
                           "jobs" if alias == "worker" else "checkout", len(captures[alias]), lines[alias],
                           (bad,) if alias == "worker" else ()) for alias in aliases)
    return Sample(Incident("Checkout timeout", sources, tuple(events)), captures)
