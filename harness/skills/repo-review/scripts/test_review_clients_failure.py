"""A failed run with only a fallback reason keeps a redacted event excerpt and stderr tail."""
from __future__ import annotations

import json
import sys

import pytest
from pathlib import Path

_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

import review_clients as rc  # noqa: E402
import review_clients_codex as rcco  # noqa: E402
import review_clients_exec as rce  # noqa: E402
import review_clients_failure as rcfail  # noqa: E402
import review_packet_types as rpt  # noqa: E402

SECRET = "sk-" + "live1234567890abcdef"  # built at run time: a literal would trip the commit secret scan
BEARER = "abcdefghij" + "klmnop"


def _failed_run() -> tuple[rce.SubprocessOutcome, str | None]:
    event = {"type": "turn.failed", "upstream_note": "overloaded, key " + SECRET + " " + "x" * 400}
    stdout = json.dumps({"type": "turn.started"}) + "\n" + json.dumps(event) + "\n"
    stderr = "\n".join(f"line {i}" for i in range(30)) + "\nAuthorization: " + "Bearer " + BEARER + "\n"
    outcome = rce.SubprocessOutcome(1, stdout.encode(), stderr.encode(), False, False, False, False, 631.0)
    return outcome, rcco.parse_codex_output(outcome, None).error


def test_unlisted_key_failure_keeps_redacted_300_chars_and_last_20_stderr_lines() -> None:
    outcome, error = _failed_run()
    assert rcfail.is_fallback_reason(error)
    detail = rcfail.failure_detail(outcome, error)
    assert detail is not None
    assert len(detail["raw_event"]) <= 300 and "turn.failed" in detail["raw_event"]
    assert SECRET not in json.dumps(detail) and BEARER not in json.dumps(detail)
    assert "[REDACTED]" in detail["raw_event"]
    assert len(detail["stderr_tail"]) == 20 and detail["stderr_tail"][-2] == "line 29"


@pytest.mark.parametrize("line, secret", [
    ("fetch https://deploy:" + "hunter2pass" + "@host.example/x failed", "hunter2pass"),
    ("key id " + "AKIA" + "ABCDEFGHIJKLMNOP" + " refused", "ABCDEFGHIJKLMNOP"),
    ("Cookie: session=" + "abc123def; other=zz9", "abc123def"),
    ("GET /v1/x?sig=" + "zzz999" + "&n=1 500", "zzz999"),
    ("passwd = " + "opensesame", "opensesame"),
])
def test_redact_covers_url_passwords_key_ids_cookies_and_query_values(line: str, secret: str) -> None:
    out = rcfail.redact(line)
    assert secret not in out and "[REDACTED]" in out


def test_known_error_text_adds_no_detail_and_run_record_carries_it() -> None:
    outcome, error = _failed_run()
    assert rcfail.failure_detail(outcome, "rate limit exceeded") is None
    recipient = rpt.RecipientBinding(1, "openai", "gpt-6.3-astra", "Astra", "codex", "x", "persistent", False)
    inv = rc.ClientInvocation(("codex",), "/tmp", {}, b"", "gpt-6.3-astra", "persistent", ("gpt-6.3-astra",))
    parsed = rcco.parse_codex_output(outcome, None)
    result = rc._result_from_subprocess(recipient, inv, outcome, parsed, cleaned=True, bytes_sent=1, timeout_seconds=9.0)
    assert result.status == rc.STATUS_FAILED
    assert result.to_dict()["failure_detail"]["raw_event"].startswith("{")
