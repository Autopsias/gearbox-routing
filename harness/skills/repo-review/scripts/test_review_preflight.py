"""Tests for review_preflight.py and the review_run.py --preflight flag."""
from __future__ import annotations

import sys
from pathlib import Path

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import review_packet_policy as rpp  # noqa: E402
import review_packet_scan as rps  # noqa: E402
import review_preflight as rpre  # noqa: E402


def _policy(day: str, root: str) -> rpp.TrustedPolicy:
    text = (
        "codex_peer:\n  data_sensitivity_guard:\n    egress_opt_ins:\n"
        f"      - repo_path: {root}\n        approved_by: Owner\n        date: {day}\n        expiry: 2999-01-01\n"
    )
    return rpp.TrustedPolicy(True, "r.yaml", text, True)


def test_restricted_repo_prints_allowed_and_refused_with_exact_entry(tmp_path, monkeypatch):
    monkeypatch.setattr(rpp, "verify_policy_provenance", lambda p, r: (True, None))
    day = rpp.current_date_iso()
    root = str(tmp_path.resolve())
    sens = rps.RepoSensitivityVerdict(root, False, ".env", None, (), None, True, day)
    rows = rpre.evaluate(_policy(day, root), sens)
    assert rows["openai"]["status"] == "allowed"
    assert rows["anthropic"]["status"] == "refused"
    entry = rows["anthropic"]["add_entry"]
    assert entry["repo_path"] == root and entry["date"] == day and entry["expiry"] > day
    assert rows["anthropic"]["add_to_block"].endswith("anthropic_egress_opt_ins")
    assert "add_entry" not in rows["openai"]


def test_clean_repo_allows_every_provider(tmp_path, monkeypatch):
    monkeypatch.setattr(rpp, "verify_policy_provenance", lambda p, r: (True, None))
    day = rpp.current_date_iso()
    sens = rps.RepoSensitivityVerdict(str(tmp_path.resolve()), True, None, None, (), None, True, day)
    rows = rpre.evaluate(_policy(day, "/x"), sens)
    assert {r["status"] for r in rows.values()} == {"allowed"}
