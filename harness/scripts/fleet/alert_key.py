"""One stable identity for an alert, so its first_seen date survives a re-run.

Two runs raise "the same" alert when severity, source, repo, plan and text all
match once a COUNT inside the text is ignored (a growing number must not reset
the age) and the plan's own "<plan>: " prefix is dropped, exactly as
alert_family() in alerts.py does it. Two DIFFERENT alerts that happen to share
everything else (same plan, same source, different severity or text) must not
collapse onto one key — see the module note in snapshot.py's stamp_first_seen
for why severity and text stay in the key even when plan is present.

A KEY IDENTIFIES A FAMILY, NOT ONE ALERT. Ignoring digits is what keeps a
growing count from resetting an age, and it also collapses two alerts that
differ only in a number — "slot s1 is stuck" and "slot s2 is stuck" share one
key. Both callers handle that themselves, and neither can be dropped:
snapshot.py's _ordinal_keys() adds a #2, #3 suffix so each alert keeps its own
first_seen, and explain.read_diagnosis() compares the stored alert's RAW text so
one sibling's diagnosis is never shown on the other's row. Narrowing the key to
fix that would be worse: a count changes almost every hourly run, so a
count-sensitive key would buy a fresh $0.23 diagnosis for the same problem all
day and burn the daily cap on it.

This is the one place that builds an alert's identity. snapshot.py imports it
to carry first_seen forward; nobody re-implements the normalisation.
"""
import hashlib
import re

from alerts import alert_family

_DIGITS = re.compile(r"\d+")


def alert_key(alert):
    """A stable string identity for one alert, ignoring any count in its text."""
    severity, source, text = alert_family(alert)
    text = _DIGITS.sub("#", text)
    return "|".join([severity, source or "", alert.get("repo") or "",
                      alert.get("plan") or "", text])


def alert_key_filename(key):
    """A filesystem-safe filename for a key: 16 hex chars of its sha256 + .json."""
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16] + ".json"
