#!/usr/bin/env python3
"""Top-of-page hardening readiness banner — validation, fallback, hash, and CLI stamp.

Run: ./scripts/pytest-m -q -p no:cacheprovider skills/plan-builder/scripts/test_hardening_banner.py
"""

import copy
import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import hardening_banner as hb  # noqa: E402


_BASE_SPEC = {
    "title": "Hardening banner fixture",
    "categories": [{"key": "core", "label": "Core"}],
    "items": [
        {
            "id": "it-1",
            "title": "Implement widget",
            "category": "core",
            "human_summary": "Adds the widget.",
            "deliverable": "widget.py",
            "touches": "widget.py",
        }
    ],
    "sessions": [
        {
            "id": "s01",
            "title": "Build widget",
            "model": "Sonnet",
            "effort": "medium",
            "items": ["it-1"],
            "prompt": "Build widget.py and test it.",
            "dispatch": {"subagent_type": None, "depends_on": []},
        }
    ],
    "infographic": {
        "type": "phase-journey",
        "phases": [{"label": "Build", "sessions": ["s01"]}],
    },
}


def _spec(hardening=None):
    s = copy.deepcopy(_BASE_SPEC)
    if hardening is not None:
        s["hardening"] = hardening
    return s


def test_unhardened_state_when_no_metadata_or_summary(tmp_path):
    s = _spec()
    hb.validate_hardening(s)
    html = hb.render_hardening_banner(s, plan_dir=tmp_path)
    assert 'data-hardening-state="unhardened"' in html
    assert 'data-hardening-source="none"' in html
    assert "Not yet hardened" in html


def test_ready_state_with_matching_spec_hash(tmp_path):
    s = _spec()
    sha = hb.compute_spec_hash(s)
    s["hardening"] = {
        "timestamp": "2026-11-29T22:40:00Z",
        "mode": "full",
        "hardenings_applied": 12,
        "blockers_remaining": 0,
        "verify_outcome": "converged@r2",
        "recommend_exit_now": True,
        "spec_sha256": sha,
    }
    hb.validate_hardening(s)
    html = hb.render_hardening_banner(s, plan_dir=tmp_path)
    assert 'data-hardening-state="ready"' in html
    assert "Hardened · Ready to execute" in html
    assert "12 hardenings" in html
    assert "verify: converged@r2" in html
    assert "2026-11-29 22:40 UTC" in html


def test_ready_state_survives_builder_stamps_created_and_research_env(tmp_path):
    s = _spec()
    sha = hb.compute_spec_hash(s)
    s["hardening"] = {
        "timestamp": "2026-11-29T22:40:00Z",
        "mode": "full",
        "hardenings_applied": 12,
        "blockers_remaining": 0,
        "verify_outcome": "converged@r2",
        "recommend_exit_now": True,
        "spec_sha256": sha,
    }
    # Simulate build_plan.stamp_spec adding clock-derived builder stamps
    s["created"] = "2026-11-29"
    s["research_env"] = {"available": True, "signals": ["mcp:exa"]}
    html = hb.render_hardening_banner(s, plan_dir=tmp_path)
    assert 'data-hardening-state="ready"' in html


def test_stale_state_when_spec_mutated_after_hardening(tmp_path):
    s = _spec()
    sha = hb.compute_spec_hash(s)
    s["hardening"] = {
        "timestamp": "2026-11-29T22:40:00Z",
        "mode": "full",
        "hardenings_applied": 4,
        "blockers_remaining": 0,
        "recommend_exit_now": True,
        "spec_sha256": sha,
    }
    # Mutate spec after hardening
    s["sessions"][0]["prompt"] = "Build widget.py differently."
    html = hb.render_hardening_banner(s, plan_dir=tmp_path)
    assert 'data-hardening-state="stale"' in html
    assert "Edited since hardening" in html


def test_blocked_state_and_priority_over_stale(tmp_path):
    s = _spec()
    sha = hb.compute_spec_hash(s)
    s["hardening"] = {
        "timestamp": "2026-11-29T22:40:00Z",
        "mode": "full",
        "hardenings_applied": 3,
        "blockers_remaining": 2,
        "verify_outcome": "deadlock@r3",
        "recommend_exit_now": False,
        "spec_sha256": sha,
    }
    # Even if spec is edited, blocked must NOT downgrade to stale
    s["sessions"][0]["prompt"] = "Edited prompt while still blocked."
    html = hb.render_hardening_banner(s, plan_dir=tmp_path)
    assert 'data-hardening-state="blocked"' in html
    assert "2 blocking plan-killers remaining" in html
    assert "spec edited since last run" in html


@pytest.mark.parametrize(
    "summary_text,expected_state",
    [
        (
            "## /plan-harden Summary\n"
            "**Run metadata**: timestamp 2026-11-29T22:40:00Z, version v1.0.0\n"
            "**Phases run**: adversarial ✓ 18 hardenings, verify=converged@r2\n"
            "plan-harden:\n"
            "  hardenings_applied: 18\n"
            "  blockers_remaining: 0\n"
            "  recommend_exit_now: yes\n",
            "ready",
        ),
        (
            "## /plan-harden Summary\n"
            "**Run metadata**: timestamp 2026-11-29T22:10:00Z, version v1.0.0\n"
            "plan-harden:\n"
            "  hardenings_applied: 5\n"
            "  blockers_remaining: 1\n"
            "  recommend_exit_now: no\n",
            "blocked",
        ),
        (
            "## /plan-harden Summary\n(incomplete file without hand-off envelope)\n",
            "unhardened",
        ),
    ],
)
def test_summary_file_fallback(tmp_path, summary_text, expected_state):
    (tmp_path / "PLAN-HARDEN-SUMMARY.md").write_text(summary_text, encoding="utf-8")
    s = _spec()
    html = hb.render_hardening_banner(s, plan_dir=tmp_path)
    assert f'data-hardening-state="{expected_state}"' in html
    if expected_state != "unhardened":
        assert 'data-hardening-source="summary_file"' in html


@pytest.mark.parametrize(
    "bad_hardening,match",
    [
        ("yes", "must be an object"),
        ({"blockers_remaining": 0, "recommend_exit_now": True}, "timestamp"),
        ({"timestamp": "2026-11-29T00:00:00Z", "blockers_remaining": -1, "recommend_exit_now": False}, "blockers_remaining"),
        ({"timestamp": "2026-11-29T00:00:00Z", "blockers_remaining": True, "recommend_exit_now": False}, "blockers_remaining"),
        ({"timestamp": "2026-11-29T00:00:00Z", "blockers_remaining": 0, "recommend_exit_now": "yes"}, "recommend_exit_now"),
        ({"timestamp": "2026-11-29T00:00:00Z", "blockers_remaining": 1, "recommend_exit_now": True}, "cannot be true"),
        ({"timestamp": "2026-11-29T00:00:00Z", "blockers_remaining": 0, "recommend_exit_now": True, "mode": "bogus"}, "mode"),
        ({"timestamp": "2026-11-29T00:00:00Z", "blockers_remaining": 0, "recommend_exit_now": True, "spec_sha256": "short"}, "spec_sha256"),
    ],
)
def test_validate_hardening_rejects_bad_shapes(bad_hardening, match):
    with pytest.raises(ValueError, match=match):
        hb.validate_hardening(_spec(bad_hardening))


def _stamped(blockers=0, recommend=True):
    s = _spec()
    s["hardening"] = {
        "timestamp": "2026-11-30T01:50:00Z",
        "blockers_remaining": blockers,
        "recommend_exit_now": recommend,
        "spec_sha256": hb.compute_spec_hash(s),
    }
    return s


@pytest.mark.parametrize(
    "envelope, state",
    [
        ("  blockers_remaining: 0   # prerequisite gated by s01\n  recommend_exit_now: yes\n", "ready"),
        ("  blockers_remaining: 1   # not landed\n  recommend_exit_now: no\n", "stale"),
        ("  blockers_remaining: 0\n  recommend_exit_now: no\n", "stale"),
    ],
)
def test_summary_that_disagrees_with_stamp_is_flagged(tmp_path, envelope, state):
    (tmp_path / "PLAN-HARDEN-SUMMARY.md").write_text("## /plan-harden Summary\n" + envelope, encoding="utf-8")
    html = hb.render_hardening_banner(_stamped(), plan_dir=tmp_path)
    assert f'data-hardening-state="{state}"' in html
    assert ("Records disagree" in html) == (state == "stale")


def test_summary_block_is_inserted_once_before_main_end(tmp_path):
    (tmp_path / "PLAN-HARDEN-SUMMARY.md").write_text("## /plan-harden Summary\n<b>x</b>\n", encoding="utf-8")
    html = hb.insert_summary_block("<main>body</main>\n<p>a</main> in text</p>", tmp_path)
    assert html.count("PLAN-HARDEN-SUMMARY:BEGIN") == 1
    assert html.index("PLAN-HARDEN-SUMMARY:END") < html.rindex("</main>")
    assert "&lt;b&gt;x&lt;/b&gt;" in html
    assert hb.insert_summary_block("<main></main>", tmp_path / "absent") == "<main></main>"


def test_plan_execute_carry_keeps_one_block_when_the_builder_wrote_it(tmp_path):
    sys.path.insert(0, str(SCRIPT_DIR.parent.parent / "plan-execute" / "scripts"))
    import harden_block  # noqa: E402

    (tmp_path / "PLAN-HARDEN-SUMMARY.md").write_text("## /plan-harden Summary\n", encoding="utf-8")
    built = hb.insert_summary_block("<main>x</main>", tmp_path)
    assert harden_block.carry(built, built).count("PLAN-HARDEN-SUMMARY:BEGIN") == 1


@pytest.mark.parametrize("blockers,expected", [(0, "stale"), (1, "blocked")])
def test_missing_review_hash_never_confirms_readiness(tmp_path, blockers, expected):
    s = _stamped(blockers, not blockers)
    del s["hardening"]["spec_sha256"]
    s["sessions"][0]["prompt"] = "Build a different widget."
    html = hb.render_hardening_banner(s, plan_dir=tmp_path)
    assert f'data-hardening-state="{expected}"' in html
    if not blockers:
        assert "Review version unverified" in html


def test_html_escaping_in_banner(tmp_path):
    s = _spec(
        {
            "timestamp": "2026-11-29T22:40:00Z",
            "blockers_remaining": 0,
            "recommend_exit_now": True,
            "verify_outcome": "<script>alert(1)</script>",
        }
    )
    html = hb.render_hardening_banner(s, plan_dir=tmp_path)
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html


def test_cli_stamp_hardening_round_trip_and_staleness(tmp_path):
    plan_dir = tmp_path / "demo-plan"
    plan_dir.mkdir()
    spec_path = plan_dir / "spec.json"
    spec_path.write_text(json.dumps(_BASE_SPEC, indent=2) + "\n", encoding="utf-8")

    # 1. Initial build -> unhardened banner positioned above status card
    subprocess.run(
        [sys.executable, str(SCRIPT_DIR / "build_plan.py"), str(spec_path), str(plan_dir)],
        capture_output=True,
        text=True,
        check=True,
    )
    plan_html = (plan_dir / "PLAN.html").read_text(encoding="utf-8")
    assert 'data-hardening-state="unhardened"' in plan_html
    assert plan_html.index('id="hardening-banner"') < plan_html.index('id="up-next"')
    manifest = json.loads((plan_dir / "manifest.json").read_text(encoding="utf-8"))
    assert "hardening" not in manifest

    # 2. Rebuild with --stamp-hardening -> writes spec.json, renders ready, carries to manifest
    stamp = json.dumps(
        {
            "timestamp": "2026-11-29T22:55:00Z",
            "mode": "full",
            "hardenings_applied": 7,
            "blockers_remaining": 0,
            "verify_outcome": "approved@r2",
            "recommend_exit_now": True,
        }
    )
    subprocess.run(
        [
            sys.executable,
            str(SCRIPT_DIR / "build_plan.py"),
            str(spec_path),
            str(plan_dir),
            "--rebuild",
            "--stamp-hardening",
            stamp,
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    stamped_spec = json.loads(spec_path.read_text(encoding="utf-8"))
    assert len(stamped_spec["hardening"]["spec_sha256"]) == 64
    plan_html = (plan_dir / "PLAN.html").read_text(encoding="utf-8")
    assert 'data-hardening-state="ready"' in plan_html
    manifest = json.loads((plan_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["hardening"]["blockers_remaining"] == 0

    # 3. Plain --rebuild without edits -> stays ready
    subprocess.run(
        [
            sys.executable,
            str(SCRIPT_DIR / "build_plan.py"),
            str(spec_path),
            str(plan_dir),
            "--rebuild",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert 'data-hardening-state="ready"' in (plan_dir / "PLAN.html").read_text(encoding="utf-8")

    # 4. Mutate spec.json and --rebuild -> flips to stale
    stamped_spec["sessions"][0]["prompt"] = "Changed after hardening."
    spec_path.write_text(json.dumps(stamped_spec, indent=2) + "\n", encoding="utf-8")
    subprocess.run(
        [
            sys.executable,
            str(SCRIPT_DIR / "build_plan.py"),
            str(spec_path),
            str(plan_dir),
            "--rebuild",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert 'data-hardening-state="stale"' in (plan_dir / "PLAN.html").read_text(encoding="utf-8")

def _review_plan(tmp_path, outcome="converged@r2"):
    spec = _spec()
    spec["hardening"] = {
        "spec_sha256": hb.compute_spec_hash(spec),
        "recommend_exit_now": True,
        "blockers_remaining": 0,
        "verify_outcome": outcome,
    }
    folder = tmp_path / "_codex"
    folder.mkdir()
    (folder / "verify-r1.old.last-message.txt").write_text("VERDICT: REVISE")
    return spec, folder


@pytest.mark.parametrize("report", [
    "VERDICT: REVISE\n\n### Remaining checks\n| Earlier item | PASS |",
    "**Verdict:** REVISE",
    "## Findings\n**REVISE**",
    "VERDICT: PASS\nVERDICT: REVISE",
    "",
    "Testing finished. PASS appears in a table only.",
])
def test_unconfirmed_review_blocks_ready_stamp(tmp_path, report):
    spec, folder = _review_plan(tmp_path)
    (folder / "verify-r2.20261214-2317.last-message.txt").write_text(report)
    html = hb.render_hardening_banner(spec, tmp_path)
    assert 'data-hardening-state="blocked"' in html
    assert "independent review" in html.lower()


def test_matching_pass_supersedes_earlier_round(tmp_path):
    spec, folder = _review_plan(tmp_path)
    (folder / "verify-r2.new.last-message.txt").write_text("VERDICT: PASS")
    assert hb.resolve_hardening_state(spec, tmp_path)["state"] == "ready"
    (folder / "verify-r2.other.last-message.txt").write_text("VERDICT: REVISE")
    assert hb.resolve_hardening_state(spec, tmp_path)["state"] == "blocked"


def test_named_followup_must_pass_when_numbered_report_absent(tmp_path):
    spec, folder = _review_plan(tmp_path, "converged@r3")
    (tmp_path / "PLAN-HARDEN-SUMMARY.md").write_text(
        "[independent review](_codex/verify-base-spend.last-message.txt)\n"
        "blockers_remaining: 0\nrecommend_exit_now: yes\n"
    )
    report = folder / "verify-base-spend.last-message.txt"
    for content, expected in [(None, "blocked"), ("VERDICT: REVISE", "blocked"),
                              ("## Findings\n\n**PASS — No material findings.**", "ready")]:
        if content:
            report.write_text(content)
        assert hb.resolve_hardening_state(spec, tmp_path)["state"] == expected


def test_summary_only_conflict(tmp_path):
    _, folder = _review_plan(tmp_path)
    (tmp_path / "PLAN-HARDEN-SUMMARY.md").write_text(
        "verify=converged@r2\nblockers_remaining: 0\nrecommend_exit_now: yes\n"
    )
    (folder / "verify-r2.last-message.txt").write_text("VERDICT: REVISE")
    assert hb.resolve_hardening_state(_spec(), tmp_path)["state"] == "blocked"


@pytest.mark.parametrize("verdict, expected", [("PASS", "ready"), ("REVISE", "blocked"), ("", "blocked")])
def test_multiline_handoff_must_agree_with_headline(tmp_path, verdict, expected):
    spec, folder = _review_plan(tmp_path)
    (folder / "verify-r2.final.last-message.txt").write_text(
        f"## Findings\n\n**PASS — No material findings.**\n\nVerdict:\n{verdict}. Detailed review."
    )
    assert hb.resolve_hardening_state(spec, tmp_path)["state"] == expected


def test_explicit_revision_in_stamp_overrides_recommendation(tmp_path):
    spec, _ = _review_plan(tmp_path, "REVISE")
    assert hb.resolve_hardening_state(spec, tmp_path)["state"] == "blocked"



def test_explicit_round_log_must_exist_even_without_codex_folder(tmp_path):
    spec = _spec()
    (tmp_path / "PLAN-HARDEN-SUMMARY.md").write_text(
        "verify=converged@r2, log=_codex/verify-r2.20261214-2317.last-message.txt\n"
        "blockers_remaining: 0\nrecommend_exit_now: yes\n"
    )
    assert hb.resolve_hardening_state(spec, tmp_path)["state"] == "blocked"


def test_cli_stamp_hardening_normalizes_list_touches_before_hashing(tmp_path):
    """List-typed item.touches normalized by validate_spec must not render stale on the same build."""
    plan_dir = tmp_path / "list-touches-plan"
    plan_dir.mkdir()
    spec_data = json.loads(json.dumps(_BASE_SPEC))
    spec_data["items"][0]["touches"] = ["src/alpha.py", "src/beta.py"]
    spec_path = plan_dir / "spec.json"
    spec_path.write_text(json.dumps(spec_data, indent=2) + "\n", encoding="utf-8")

    stamp = json.dumps(
        {
            "timestamp": "2026-12-16T13:04:00Z",
            "mode": "full",
            "hardenings_applied": 3,
            "blockers_remaining": 0,
            "verify_outcome": "approved@r1",
            "recommend_exit_now": True,
        }
    )
    subprocess.run(
        [
            sys.executable,
            str(SCRIPT_DIR / "build_plan.py"),
            str(spec_path),
            str(plan_dir),
            "--rebuild",
            "--stamp-hardening",
            stamp,
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    stamped_spec = json.loads(spec_path.read_text(encoding="utf-8"))
    assert stamped_spec["hardening"]["spec_sha256"] == hb.compute_spec_hash(stamped_spec)
    assert 'id="hardening-banner" data-hardening-state="ready"' in (plan_dir / "PLAN.html").read_text(
        encoding="utf-8"
    )

    subprocess.run(
        [sys.executable, str(SCRIPT_DIR / "build_plan.py"), str(spec_path), str(plan_dir), "--rebuild"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert 'id="hardening-banner" data-hardening-state="ready"' in (plan_dir / "PLAN.html").read_text(
        encoding="utf-8"
    )
