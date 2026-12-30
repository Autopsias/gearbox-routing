"""add-session / amend-session --blocking-rule, and the drift check on a copied plan."""
import json
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import manifest_io as mio  # noqa: E402
import plan_mutate as pm  # noqa: E402
import run  # noqa: E402
from test_plan_mutate import _sessions  # noqa: E402
from test_shipping import make_plan  # noqa: E402

RULE = "(1) a stored result changes. Scope: one user, one Mac."


@pytest.fixture
def plan(tmp_path):
    return str(make_plan(tmp_path, _sessions()))


def _add(plan, **kw):
    return pm.add_session(plan, sid="s04", title="Added", new_items=["w-04|work|X"],
                          task_class="standard_build", **kw)


def _verify(plan, sid="s04"):
    return mio.session_by_id(mio.load_manifest(plan))[sid].get("verify") or {}


def test_the_cli_writes_the_rule_into_the_manifest(plan, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", [
        "run.py", "add-session", plan, "--id", "s04", "--title", "Added",
        "--new-item", "w-04|work|X", "--task-class", "standard_build",
        "--gates", "llm-review-high", "--blocking-rule", RULE])
    run.main()
    assert json.loads(capsys.readouterr().out)["op"] == "add-session"
    assert _verify(plan)["blocking_rule"] == RULE
    monkeypatch.setattr(sys, "argv", [
        "run.py", "amend-session", plan, "--session", "s04", "--blocking-rule", "(1) new"])
    run.main()
    assert _verify(plan)["blocking_rule"] == "(1) new"
    assert _verify(plan)["gates"] == ["llm-review-high"]


def test_no_rule_leaves_the_field_out(plan):
    _add(plan, gates=["llm-review-high"])
    assert "blocking_rule" not in _verify(plan)


@pytest.mark.parametrize("gates,rule,why", [((), RULE, "needs a session with a verify gate"),
                                            (("llm-review-high",), "  ", "is blank")])
def test_a_rule_that_no_reviewer_can_use_is_refused(plan, gates, rule, why):
    with pytest.raises(pm.MutationError, match=why):
        _add(plan, gates=gates, blocking_rule=rule)
    assert "s04" not in mio.session_by_id(mio.load_manifest(plan))


def test_amend_refuses_a_rule_on_a_session_with_no_gate(plan):
    with pytest.raises(pm.MutationError, match="needs a session with a verify gate"):
        pm.amend_session(plan, "s03", blocking_rule=RULE)


def test_a_copied_plan_takes_a_mutation_but_real_drift_still_refuses(plan, tmp_path):
    copy = tmp_path / "elsewhere" / "copy"
    shutil.copytree(plan, copy)
    assert _add(str(copy))["builder_drift_lines"] == 0
    assert f"PLAN_LOCATION: {(copy / 'PLAN.html').resolve()}" in (copy / "PLAN.html").read_text()
    other = tmp_path / "elsewhere" / "other"
    shutil.copytree(plan, other)
    page = other / "PLAN.html"
    page.write_text(page.read_text().replace("</main>", "<p>hand edit</p>\n</main>", 1))
    with pytest.raises(pm.MutationError, match="would change 1 line"):
        _add(str(other))
