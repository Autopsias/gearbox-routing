"""Tests for session_size_lint.warn_oversized_session."""

import json
import subprocess
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import spec_warnings as sw


def _resolve_verify(session, _phases):
    return session.get("verify") or {}


def test_clean_small_session_emits_no_warning(capsys):
    spec = {
        "items": [{"id": "i1", "touches": ["app/a.py", "app/b.py", "tests/test_a.py"]}],
        "sessions": [{
            "id": "s01",
            "task_class": "agentic_build",
            "items": ["i1"],
            "verify": {"gates": ["pytest-unit", "llm-review-high"]},
        }],
    }
    sw.warn_stacked_review_tiers(spec, _resolve_verify)
    assert capsys.readouterr().err == ""


def test_oversized_session_warns_on_prod_and_total_counts(capsys):
    prod_files = [f"app/m{i}.py" for i in range(9)]
    spec = {
        "items": [{"id": "i1", "touches": prod_files}],
        "sessions": [{
            "id": "s03",
            "task_class": "linchpin",
            "items": ["i1"],
            "verify": {"gates": ["llm-review-high", "adversarial-review"]},
        }],
    }
    sw.warn_stacked_review_tiers(spec, _resolve_verify)
    err = capsys.readouterr().err
    assert "oversized session(s) s03 (9 prod / 9 total files)" in err
    assert "stack multiple LLM review gates" in err
    assert "s03 (llm-review-high, adversarial-review on 9 files)" in err
    spec["sessions"][0]["review_size_reason"] = "One shared contract. Exercise all callers together."
    sw.warn_stacked_review_tiers(spec, _resolve_verify)
    err = capsys.readouterr().err
    assert "documented. Retain all gates." in err and "Split" not in err


def test_total_files_limit_warns_even_when_prod_under_cap(capsys):
    files = [f"app/m{i}.py" for i in range(5)] + [f"tests/test_{i}.py" for i in range(8)]
    spec = {
        "items": [{"id": "i1", "touches": files}],
        "sessions": [{
            "id": "s02",
            "task_class": "standard_build",
            "items": ["i1"],
            "verify": {"gates": ["pytest-unit"]},
        }],
    }
    sw.warn_stacked_review_tiers(spec, _resolve_verify)
    err = capsys.readouterr().err
    assert "oversized session(s) s02 (5 prod / 13 total files)" in err


def test_complex_session_without_touches_warns(capsys):
    spec = {
        "items": [{"id": "i1"}],
        "sessions": [{
            "id": "s03",
            "task_class": "linchpin",
            "items": ["i1"],
            "verify": {"gates": ["pytest-unit"]},
        }],
    }
    sw.warn_stacked_review_tiers(spec, _resolve_verify)
    err = capsys.readouterr().err
    assert "non-trivial session(s) s03 (linchpin) declare no items[].touches" in err


def test_acceptance_review_session_is_exempt(capsys):
    spec = {
        "items": [{"id": "i1"}],
        "sessions": [{
            "id": "s99",
            "task_class": "linchpin",
            "acceptance_review": True,
            "items": ["i1"],
            "verify": {"gates": ["acceptance-closeout"]},
        }],
    }
    sw.warn_stacked_review_tiers(spec, _resolve_verify)
    assert "s99" not in capsys.readouterr().err


def test_cli_prints_reviewability_table_and_signals(tmp_path, capsys):
    import json
    import session_size_lint as ssl

    spec = {
        "items": [
            {"id": "i1", "touches": ["app/a.py", "tests/test_a.py"]},
            {"id": "i2", "touches": [f"app/m{i}.py" for i in range(9)]},
        ],
        "sessions": [
            {"id": "s01", "task_class": "standard_build", "items": ["i1"], "prompt": "short", "verify": {"gates": ["code-review-gate"]}},
            {
                "id": "s02",
                "task_class": "deep_reasoning",
                "items": ["i1", "i2"],
                "prompt": "x" * 6500,
                "verify": {"gates": ["llm-review-high", "adversarial-review"]},
            },
        ],
    }
    (tmp_path / "spec.json").write_text(json.dumps(spec), encoding="utf-8")
    rc = ssl.main([str(tmp_path)])
    assert rc == 0
    captured = capsys.readouterr()
    assert "| s01 | 5 | 2 | 1 | 1 | ok |" in captured.out
    assert "| s02 | 6,500 | 11 | 10 | 2 | oversized, stacked-reviews, multi-item, hint:brief>6400 |" in captured.out
    assert "oversized session(s) s02" in captured.err


def test_readonly_evidence_and_empty_list_touches_skip_missing_touches(capsys):
    import session_size_lint as ssl

    spec = {
        "items": [
            {"id": "ev", "touches": "_evidence/plan/s01-report.md"},
            {"id": "ro", "touches": []},
            {"id": "prose", "touches": "refactor auth"},
            {"id": "empty_str", "touches": ""},
        ],
        "sessions": [
            {"id": "s01", "task_class": "deep_reasoning", "items": ["ev"], "prompt": "audit", "verify": {"gates": []}},
            {"id": "s02", "task_class": "deep_reasoning", "items": ["ro"], "prompt": "audit", "verify": {"gates": []}},
            {"id": "s03", "task_class": "deep_reasoning", "items": ["prose"], "prompt": "x", "verify": {"gates": []}},
            {"id": "s04", "task_class": "deep_reasoning", "items": ["empty_str"], "prompt": "x", "verify": {"gates": []}},
        ],
    }
    table = ssl.format_reviewability_table(spec)
    assert "| s01 | 5 | 0 | 0 | 1 | ok |" in table
    assert "| s02 | 5 | 0 | 0 | 1 | ok |" in table
    assert "| s03 | 1 | 0 | 0 | 1 | missing-touches |" in table
    assert "| s04 | 1 | 0 | 0 | 1 | missing-touches |" in table
    sw.warn_stacked_review_tiers(spec, _resolve_verify)
    err = capsys.readouterr().err
    assert "s01" not in err and "s02" not in err
    assert "s03 (deep_reasoning)" in err and "s04 (deep_reasoning)" in err


def _group():
    return {
        "items": [
            {"id": "a", "touches": [f"src/a{i}.py" for i in range(5)]},
            {"id": "b", "touches": [f"src/b{i}.py" for i in range(4)]},
            {"id": "join", "touches": "src/a0.py, tests/check.py"},
        ],
        "sessions": [
            {"id": "s01", "items": ["a"], "dispatch": {"parallel_group": "work"}},
            {"id": "s02", "items": ["b"], "dispatch": {"parallel_group": "work"}},
            {"id": "s03", "items": ["join"], "dispatch": {"integrates_group": "work"},
             "verify": {"gates": ["llm-review-high", "adversarial-review"]}},
        ],
    }


def test_integration_counts_member_union_and_warns_on_combined_review(capsys):
    import session_size_lint as ssl

    spec = _group()
    sw.warn_stacked_review_tiers(spec, _resolve_verify)
    err = capsys.readouterr().err
    assert "oversized session(s) s03 (9 prod / 10 total files)" in err
    assert "s03 (llm-review-high, adversarial-review on 10 files)" in err
    assert "| s03 | 0 | 10 | 9 | 1 | oversized, stacked-reviews" in ssl.format_reviewability_table(spec)


def test_colocated_python_tests_count_toward_total_but_not_production():
    import session_size_lint as ssl

    spec = _group()
    files = ["scripts/spec_warnings.py", "scripts/test_scope.py", "scripts/scope_test.py", "test_cli.py"]
    spec["items"][0]["touches"] = ["src/contest.py", "src/a.py", "src/b.py", "src/c.py"]
    spec["items"][1]["touches"] = files + ["skills/review/test_gate.py"]
    spec["items"][2]["touches"] = []
    actual = spec["items"][0]["touches"] + spec["items"][1]["touches"]
    row = ssl.scope.preview(spec, "s03", actual_paths=actual)
    assert (row["production_files"], row["declared_files"], row["actual_files"]) == (5, 9, 9)
    assert not row["oversized"] and not row["actual_oversized"] and not row["split_groups"]
    assert row["stacked_reviews"] and row["actual_stacked_reviews"]
    ssl.require_reviewable(spec, {})
    spec["items"][1]["touches"].extend(f"src/test_extra{i}.py" for i in range(4))
    row = ssl.scope.preview(spec, "s03", actual_paths=actual + spec["items"][1]["touches"][-4:])
    assert row["production_files"] == 5 and row["oversized"] and row["actual_oversized"]


def test_dispatch_preview_reports_real_diff_and_does_not_change_spec():
    import copy
    import session_size_lint as ssl

    spec = _group()
    expected = copy.deepcopy(spec)
    estimate = ssl.scope.preview(spec, "s01", actual_paths=[f"app/{n}.py" for n in range(10)] + ["app/0.py"])
    assert estimate["declared_files"] == 5 and not estimate["oversized"]
    assert estimate["actual_files"] == 10 and estimate["actual_oversized"]
    assert ssl.scope.preview(spec, "s01", actual_paths=[])["actual_files"] == 0
    assert "actual_files" not in ssl.scope.preview(spec, "s01")
    assert spec == expected


def test_split_keeps_member_order_and_accounts_for_own_integration_paths():
    import session_size_lint as ssl

    spec = _group()
    spec["sessions"].insert(1, {"id": "s01b", "items": ["c"], "dispatch": {"parallel_group": "work"}})
    spec["items"].append({"id": "c", "touches": "src/c.py"})
    assert ssl.scope.preview(spec, "s03")["split_groups"] == [["s01", "s01b"], ["s02"]]
    assert "s01+s01b then s02" in ssl.format_reviewability_table(spec)
    spec["items"][-1]["touches"] = []
    spec["sessions"][1]["task_class"] = "linchpin"
    assert not ssl.scope.preview(spec, "s03")["missing_sessions"]
    del spec["items"][-1]["touches"]
    incomplete = ssl.scope.preview(spec, "s03")
    assert incomplete["missing_sessions"] == ["s01b"]
    assert not incomplete["split_groups"]
    spec["items"][-1]["touches"] = [f"src/c{i}.py" for i in range(10)]
    assert not ssl.scope.preview(spec, "s03")["split_groups"]


def test_new_output_requires_a_split_or_technical_reason_but_rebuild_keeps_work(tmp_path):
    import json
    import pytest
    import build_plan as bp
    from test_route_at_dispatch_build import _spec

    spec = _spec()
    spec["items"][0]["touches"] = ", ".join(f"src/change{i}.py" for i in range(9))
    out = tmp_path / "plan"
    for reason in (None, " ", True):
        spec["sessions"][0]["review_size_reason"] = reason
        with pytest.raises(ValueError, match="s01.*review_size_reason"):
            bp.build(spec, out)
        assert not out.exists()
    why = "All protocol consumers must switch together. The contract test compares every consumer."
    spec["sessions"][0]["review_size_reason"] = why
    bp.build(spec, out)
    assert json.loads((out / "spec.json").read_text())["sessions"][0]["review_size_reason"] == why
    manifest = json.loads((out / "manifest.json").read_text())
    assert bp.session_size_lint.scope.preview(manifest, "s01")["review_size_reason"] == why
    del spec["sessions"][0]["review_size_reason"]
    state = (out / "run_state.json").read_bytes()
    bp.build(spec, out, preserve_state=True)
    assert (out / "run_state.json").read_bytes() == state


def test_cli_previews_generated_integrations_before_build(tmp_path, capsys):
    import json
    import session_size_lint as ssl

    spec = _group()
    spec["sessions"].pop()
    for member in spec["sessions"]:
        member["dispatch"]["isolation"] = "worktree"
    path = tmp_path / "spec.json"
    path.write_text(json.dumps(spec))
    assert ssl.main([str(path)]) == 0
    captured = capsys.readouterr()
    assert "work-integration" in captured.out
    assert "split s01 then s02" in captured.out
    assert "9 prod / 9 total files" in captured.err
    assert json.loads(path.read_text()) == spec


def test_preview_counts_cross_repo_writes_only_under_declared_roots():
    import review_scope as scope

    spec = _group()
    session = spec["sessions"][0]
    session["task_class"] = "agentic_build"
    session["dispatch"]["codex_shell"] = {"writable_roots": ["~/apps/A", "~/apps/B"]}
    paths = ["~/apps/A/src/m.py", "~/apps/B/src/m.py", "~/apps/A/src/./m.py"]
    spec["items"][0]["touches"] = ", ".join(paths)
    row = scope.preview(spec, "s01")
    assert row["declared_files"] == 2 and not row["missing_sessions"]
    for outside in ("~/apps/A-copy/src/m.py", "~/apps/A/../other/m.py", "~/unknown.py", "~/../unknown.py"):
        spec["items"][0]["touches"] = [outside]
        assert scope.preview(spec, "s01")["missing_sessions"] == ["s01"]
    session["dispatch"].pop("codex_shell")
    spec["items"][0]["touches"] = paths
    assert scope.preview(spec, "s01")["missing_sessions"] == ["s01"]


def test_preview_reports_partial_missing_scope_and_extra_actual_review_risk():
    import review_scope as scope

    spec = _group()
    spec["items"].append({"id": "mystery"})
    spec["sessions"][0].update(task_class="linchpin", items=["a", "mystery"])
    row = scope.preview(spec, "s03")
    assert row["missing_sessions"] == ["s01"] and not row["split_groups"]
    spec["items"][-1]["touches"] = []
    spec["items"][1]["touches"] = []
    row = scope.preview(spec, "s03", actual_paths=[f"src/{k}.py" for k in range(7)])
    assert not row["missing_sessions"]
    assert not row["stacked_reviews"] and row["actual_stacked_reviews"]


def test_authoring_refusal_precedes_writing_a_hardening_stamp(tmp_path, monkeypatch):
    import json
    import pytest
    import build_plan as bp
    from test_route_at_dispatch_build import _spec

    spec = _spec()
    spec["items"][0]["touches"] = [f"src/module{i}.py" for i in range(9)]
    source = tmp_path / "spec.json"
    source.write_text(json.dumps(spec))
    monkeypatch.setattr(sys, "argv", ["build_plan.py", str(source), str(tmp_path / "new"), "--stamp-hardening", "{}"])
    monkeypatch.setattr(bp.hb, "stamp_spec_hardening", lambda *_: pytest.fail("stamped a refused plan"))
    with pytest.raises(ValueError, match="review_size_reason"):
        bp.main()


def test_missing_member_scope_prevents_a_false_split_even_for_a_standard_build(capsys):
    import session_size_lint as ssl

    spec = _group()
    spec["sessions"].insert(1, {"id": "s01b", "task_class": "standard_build", "items": ["opaque"],
                                "dispatch": {"parallel_group": "work"}})
    spec["items"].append({"id": "opaque", "touches": "the back end"})
    row = ssl.scope.preview(spec, "s03")
    assert row["missing_sessions"] == ["s01b"] and not row["split_groups"]
    ssl.warn_oversized_session(spec)
    assert "s01b (standard_build)" in capsys.readouterr().err


def test_splitting_an_existing_plan_preserves_absolute_budgets_and_runtime(tmp_path):
    import copy
    import json
    import build_plan as bp
    from test_route_at_dispatch_build import _spec

    original = _spec()
    expanded = copy.deepcopy(original)
    expanded["sessions"].append(dict(expanded["sessions"][0], id="s03", items=[]))
    for existing_cap, expected in ((None, 2), (1, 1), (10, 2)):
        out = tmp_path / str(existing_cap)
        bp.build(copy.deepcopy(original), out)
        path = out / "run_state.json"
        state = json.loads(path.read_text())
        state["auto_overrides"] = {"auto_max_rework": 0, "auto_plan_budget_min": 600}
        state["last_batch"] = {"result": "DONE", "session_ids": ["s01"]}
        if existing_cap is not None:
            state["auto_overrides"]["budget_session_count"] = existing_cap
        path.write_text(json.dumps(state))
        bp.build(copy.deepcopy(expanded), out, preserve_state=True)
        state["auto_overrides"]["budget_session_count"] = expected
        assert json.loads(path.read_text()) == state


def test_extending_item_scope_is_not_a_split(tmp_path):
    import json
    import build_plan as bp
    from test_route_at_dispatch_build import _spec

    spec = _spec()
    out = tmp_path / "extended"
    bp.build(spec, out)
    state = (out / "run_state.json").read_bytes()
    spec["items"].append(dict(spec["items"][0], id="it-3", touches="src/c.py"))
    spec["infographic"]["phases"][0]["items"].append("it-3")
    spec["sessions"].append(dict(spec["sessions"][0], id="s03", items=["it-3"]))
    bp.build(spec, out, preserve_state=True)
    assert (out / "run_state.json").read_bytes() == state
    assert len(json.loads((out / "manifest.json").read_text())["sessions"]) == 3


def test_a_new_plan_over_the_session_limit_needs_a_reason():
    import pytest
    import session_size_lint as ssl
    rows = [{"id": f"s{i:02d}"} for i in range(ssl.MAX_PLAN_SESSIONS + 1)]
    merge = {"id": "m1", "dispatch": {"integrates_group": "g1"}}
    with pytest.raises(ValueError, match="depends_on_plans"):
        ssl.require_deliverable({"sessions": rows}, {})
    ssl.require_deliverable({"sessions": rows[1:] + [merge]}, {})           # a merge step does not count
    ssl.require_deliverable({"sessions": rows}, {"sessions": rows})         # a rebuild is not checked
    ssl.require_deliverable({"sessions": rows, "plan_size_reason": "one release"}, {})


def test_record_freeze_plus_long_proof_must_be_two_sessions():
    import pytest
    import session_size_lint as lint

    spec = {
        "items": [{"id": "i1", "touches": ["docs/removal-contract.md"]},
                  {"id": "i2", "agent_instructions": "Then do the long live proof."}],
        "sessions": [{"id": "s01", "items": ["i1", "i2"]}],
    }
    with pytest.raises(ValueError, match="s01 in two"):
        lint.require_reviewable(spec, {})
    spec["sessions"] = [{"id": "s01", "items": ["i1"]}, {"id": "s02", "items": ["i2"]}]
    lint.require_reviewable(spec, {})


def _open_plan(root, name, path, status):
    plan = root / "_plans" / name
    plan.mkdir(parents=True)
    (plan / "manifest.json").write_text(json.dumps({
        "items": [{"id": "i1", "touches": [path]}], "sessions": [{"id": "s01", "items": ["i1"]}],
    }))
    (plan / "PLAN.html").write_text(
        f'<!-- ARTICLE:s01:BEGIN -->\n<article data-id="s01" data-status="{status}">\n</article>\n<!-- ARTICLE:s01:END -->\n'
    )


def test_shared_files_names_open_plans_and_skips_finished_ones(tmp_path):
    import session_size_lint as ssl

    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    today = date.today().isoformat()
    names = [f"mine-{today}", f"open-{today}", f"done-{today}", "stale-2020-01-01", f"gone-{today}"]
    _open_plan(tmp_path, names[0], "src/a.py", "TODO")
    _open_plan(tmp_path, names[1], "src/a.py", "TODO")
    _open_plan(tmp_path, names[2], "src/a.py", "DONE")
    _open_plan(tmp_path, names[3], "src/a.py", "TODO")
    (tmp_path / "_plans_index.md").write_text(
        "".join(f"- **[t](_plans/{n}/PLAN.html)** x\n" for n in names))
    spec = {"items": [{"id": "i1", "touches": ["src/a.py"]}], "sessions": [{"id": "s01", "items": ["i1"]}]}

    report = ssl.shared_with_open_plans(spec, tmp_path / "_plans" / names[0] / "spec.json")

    assert f"- {names[1]}: src/a.py" in report
    assert names[2] not in report and "(1 compared)" in report
    assert f"Not read: {names[4]}" in report
    assert "Not compared: 1 plan(s)" in report
