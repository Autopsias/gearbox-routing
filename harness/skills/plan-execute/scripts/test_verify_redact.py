"""Regression tests for PEM-header redaction in verify.py excerpts."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import verify as vfy  # noqa: E402


def test_verify_redact_excerpt_strips_quoted_pem_header_and_body():
    hdr = "-----BEGIN " + "PRIVATE KEY-----"
    ftr = "-----END " + "PRIVATE KEY-----"
    raw = f'Quoted finding: "{hdr}\\nMIIEvQIBADANBgkqhkiG9w0BAQEFAAS\\n{ftr}"'
    cleaned = vfy._redact_excerpt(raw, max_len=4096)
    assert hdr not in cleaned
    assert ftr not in cleaned
    assert "MIIEvQIBADAN" not in cleaned
    assert "[REDACTED_PRIVATE_KEY]" in cleaned


def test_verify_redact_excerpt_strips_unterminated_pem_header():
    hdr = "-----BEGIN " + "RSA PRIVATE KEY-----"
    raw = f"note mentions {hdr} with no footer"
    cleaned = vfy._redact_excerpt(raw, max_len=4096)
    assert hdr not in cleaned
    assert "[REDACTED_PRIVATE_KEY]" in cleaned


def test_verify_redact_excerpt_keeps_the_end_of_a_long_test_run():
    """A long pytest run prints progress dots first and the failure last."""
    raw = "." * 20000 + "\nFAILED tests/test_x.py::test_y - AssertionError"
    cleaned = vfy._redact_excerpt(raw)
    assert len(cleaned) == vfy.GATE_EXCERPT_MAX
    assert cleaned.startswith("…")
    assert cleaned.endswith("FAILED tests/test_x.py::test_y - AssertionError")


def test_verify_redact_excerpt_hides_a_key_that_the_cut_would_split():
    """Redaction runs before the cut, so a key whose header is cut off stays hidden."""
    hdr, ftr = "-----BEGIN " + "PRIVATE KEY-----", "-----END " + "PRIVATE KEY-----"
    raw = f"{hdr}\n" + "MIIEvQIBADAN\n" * 1000 + f"{ftr}\nFAILED tests/test_x.py::test_y"
    cleaned = vfy._redact_excerpt(raw)
    assert "MIIEvQIBADAN" not in cleaned
    assert cleaned.endswith("FAILED tests/test_x.py::test_y")
