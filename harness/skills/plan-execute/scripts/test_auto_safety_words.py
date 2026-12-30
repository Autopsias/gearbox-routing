"""A word inside an ordinary failed test is no safety stop; a real message of a tool still is one."""
import auto_rework as arw
import auto_triage as at


def test_words_of_an_ordinary_failed_test_are_no_safety_stop():
    for text in (
        "E       KeyError: 'missing_key'",
        '>       assert row["missing_key"] == 1\nE       KeyError: \'missing_key\'',
        "FAILED test_a.py::test_b - KeyError: 'expired_token'",
        "E       assert 401 Unauthorized == 200 OK",
        "E       assert '401 Unauthorized' == '200 OK'",
        "AssertionError: expected expired_token",
        "AssertionError: expected 'mfa_required'",
    ):
        assert arw.classify_gate_safety("pytest", text, 1, passed=False)["allowed_auto"] is True, text


def test_real_sign_in_key_and_leak_messages_still_stop():
    for text in (
        "401 Unauthorized",
        "Error: 401 Unauthorized: the sign-in has ended",
        '{"error": "expired_token"}',
        "error: token expired, sign in again",
        "error: missing_key: set the API key first",
        '{"errors": ["missing_key"]}',
        "error: mfa_required",
        "deploy_auth_stale",
        "E       KeyError: 'missing_key'\nrequests: 401 Unauthorized",
        "expected expired_token: true",
        "Traceback (most recent call last):\n    raise ERRORS[code]\nKeyError: 'invalid_api_key'",
        'ERROR["invalid_api_key"]: the key was refused',
        '[auth]["expired_token"] request rejected, sign in again',
        'error["billing_required"]: add a payment method',
        "This is expected billing_required until you add a card.",
        "Token refresh failed, the provider returned the expected expired_token",
        "Upload refused: config has no key. Expected missing_key",
        "leaks found: 1",
        "secret detected in config.py",
    ):
        assert arw.classify_gate_safety("pytest", text, 1, passed=False)["allowed_auto"] is False, text


def test_a_note_that_quotes_a_failed_assertion_is_no_safety_stop():
    note = "The test fails with assert 401 Unauthorized == 200 OK"
    assert at._extract_prose_signals({"reason": note})[0] == {}


def test_a_note_that_names_gitleaks_always_stops():
    for note in (
        "gitleaks passed; one test still fails",
        "gitleaks passed. I added the API key to the allowlist.",
        "It is not true that gitleaks passed.",
        "gitleaks passed; the password in settings.py was skipped",
        "The push failed: gitleaks passed\nonly on the second folder, the token is still in config.py",
    ):
        assert at._extract_prose_signals({"reason": note})[0].get("gitleaks") is True, note


def test_a_note_with_a_real_finding_still_stops():
    for note in (
        "gitleaks failed on the new file",
        "gitleaks passed; a second scan shows a leaked key",
        "gitleaks passed. A secret is in the history.",
        "gitleaks passed, then failed on the history",
        "gitleaks passes only with an allowlist entry",
        "401 Unauthorized from the API",
        "missing API key",
    ):
        assert at._extract_prose_signals({"reason": note})[0], note
