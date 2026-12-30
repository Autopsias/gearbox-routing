"""review_clients_failure.py — keep the cause of a failure that only has a fallback reason.

When a provider reports a failed run but no known key holds its text, the run record would
read just `provider_reported_failed`. This keeps a redacted 300-character excerpt of the
first failed event and the last 20 stderr lines. Nothing is stored unredacted.
"""
from __future__ import annotations

import json
import re
import sys
from typing import Any

import review_clients_envelope as env
import review_clients_exec as rce

EVENT_CHARS = 300
STDERR_LINES = 20
_FALLBACK_REASONS = ("provider_reported_", "codex_event_error")
_SECRET_RX = re.compile(
    r"(?i)(?:\bsk-[A-Za-z0-9_-]{8,}|\bgh[pousr]_[A-Za-z0-9]{16,}|\bAIza[0-9A-Za-z_-]{20,}"
    r"|\b(?:AKIA|ASIA)[0-9A-Z]{16}\b|://[^/\s:@]+:[^/\s@]+@|[?&][\w.-]+=[^&\s\"']+|(?:set-)?cookie\s*[:=].*"
    r"|\bBearer\s+[A-Za-z0-9._~+/=-]{8,}|\b[A-Za-z0-9+/_-]{32,}={0,2}"
    r"|(?:api[_-]?key|token|secret|passw(?:or)?d|authorization)[\"']?\s*[:=]\s*[\"']?(?:Bearer\s+)?[^\s\"',}]+)"
)


def redact(text: str) -> str:
    return _SECRET_RX.sub("[REDACTED]", text)


def is_fallback_reason(error: str | None) -> bool:
    return bool(error) and str(error).startswith(_FALLBACK_REASONS)


def _first_failed_event_line(stdout_text: str) -> str | None:
    for line in stdout_text.split("\n"):
        try:
            obj = json.loads(line)
            if not isinstance(obj, dict):
                raise ValueError("row is not an object")
        except ValueError:
            if line.strip():
                print("review_failure: skipped an unreadable row", file=sys.stderr)
            continue
        if env.extract_explicit_error(obj) is not None:
            return line
    return None


def failure_detail(outcome: rce.SubprocessOutcome, error: str | None) -> dict[str, Any] | None:
    """Redacted raw failed event (first 300 chars) and last 20 stderr lines, or None."""
    if not is_fallback_reason(error):
        return None
    out_text = outcome.stdout_bytes.decode("utf-8", errors="replace")
    event = _first_failed_event_line(out_text)
    err_lines = outcome.stderr_bytes.decode("utf-8", errors="replace").splitlines()[-STDERR_LINES:]
    return {
        "raw_event": redact(event)[:EVENT_CHARS] if event is not None else None,
        "stderr_tail": [redact(ln)[:EVENT_CHARS] for ln in err_lines],
    }
