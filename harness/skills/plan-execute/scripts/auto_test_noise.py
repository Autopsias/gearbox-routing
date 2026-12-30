"""Words that an ordinary failed test carries, taken out of a text before the safety rails read it.

This is a safety rail: only the shapes below are taken out, so anything else still stops the run.
"""
import re

_STOP_IDS = r"(?:missing_key|expired_token|mfa_required|credentials_required|billing_required|deploy_auth_stale|invalid_api_key)"
# Each shape needs the mark of a test report: the same words in a tool's own message still stop.
_KEYERROR = re.compile(rf"^(?:E[ \t]+|FAILED \S+ - )KeyError:\s*(['\"])(?P<id>{_STOP_IDS})\1", re.I | re.M)  # a lookup in a dict
_SUBSCRIPT = re.compile(rf"(?<=[\w\])])\[\s*(['\"])(?P<id>{_STOP_IDS})\1\s*\]", re.I)  # never a JSON list
_ASSERTION = re.compile(
    rf"(?<=\bAssertionError: )expected\s+(['\"]?){_STOP_IDS}\b\1(?!\s*[:=])"
    r"|(?<=\bassert )(['\"]?)401\s+unauthorized\2(?=\s*[=!]=)",
    re.I,
)


def drop_test_noise(text: str) -> str:
    """`text` without the words that only an ordinary failed test carries."""
    looked_up = {m["id"].lower() for m in _KEYERROR.finditer(text)}
    # The source line of a lookup is noise only beside the KeyError that it raised.
    text = _SUBSCRIPT.sub(lambda m: " " if m["id"].lower() in looked_up else m[0], text)
    return _ASSERTION.sub(" ", _KEYERROR.sub(" ", text))
