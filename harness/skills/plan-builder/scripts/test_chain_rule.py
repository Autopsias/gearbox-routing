#!/usr/bin/env python3
"""The pure-chain refusal (chain_rule.py): first build only, a link names a result.

Run: pytest skills/plan-builder/scripts/test_chain_rule.py -q
"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import build_plan  # noqa: E402
import chain_rule  # noqa: E402


def _chain(why=None):
    import parallel_shaping_fixtures as shaping
    spec = shaping.chained_justified()
    spec["serial_reason"] = "a general note"
    spec["sessions"][2]["dispatch"].pop("depends_why")
    spec["sessions"][1]["dispatch"].pop("depends_why")
    if why is not None:
        spec["sessions"][1]["dispatch"]["depends_why"] = why
        spec["sessions"][2]["dispatch"]["depends_why"] = {"s02": "w-02: the result"}
    return spec


def _first_build(spec):
    build_plan.validate_spec(spec)
    chain_rule.check(spec, build_plan.parallelism_report(spec),
                     build_plan._session_layers(spec["sessions"]), build_plan._pcon)


def test_load_reason_is_refused():
    with pytest.raises(ValueError, match="names no result"):
        _first_build(_chain({"s01": "s01 first, because the Mac is busy"}))


@pytest.mark.parametrize("why,needle", [
    (None, '"parallel_group": "g1"'),  # serial_reason no longer answers a link
    ({"s03": "src/alpha.py"}, "not in depends_on"),
    ({"s01": "src/beta.py: the later session's own file"}, "names no result"),
    ({"s01": "src/alpha.pyc"}, "names no result"),
    (["src/alpha.py"], "must be an object"),
    ({"s01": "src/alpha.py/unrelated"}, "names no result"),
    ({"s01": "w-01/unrelated"}, "names no result"),
    ({"s01": "other/src/alpha.py"}, "names no result"),
    ({"s01": "src/alpha.py.bak"}, "names no result"),
    ({"s01": "w-01-old"}, "names no result"),
    ({"s01": "src/alpha.py/[id]"}, "names no result"),
])
def test_chain_link_refused(why, needle):
    with pytest.raises(ValueError, match=needle):
        _first_build(_chain(why))


@pytest.mark.parametrize("text", [
    "./src/alpha.py: the table", "`src/alpha.py`.", "the table (src//alpha.py)", "w-01: the table",
    "src/alpha.py--the table", "src/alpha.py|table", "\u00absrc/alpha.py\u00bb", "src/alpha.py\u2026",
    "src/./alpha.py/", "*w-01*",
])
def test_equivalent_spelling_is_accepted(text):
    _first_build(_chain({"s01": text}))


@pytest.mark.parametrize("path", ["app/[id]/page.tsx", "app/(auth)/x.ts", "my docs/a.md"])
def test_listed_path_with_brackets_or_spaces_is_accepted(path):
    spec = _chain({"s01": f"{path}: the table"})
    spec["items"][0]["touches"] = path
    _first_build(spec)


def test_pasted_group_keeps_a_named_link_across_a_session():
    """s03 needs s01's result, so the three must not share one group."""
    spec = _chain()
    spec["sessions"][2]["dispatch"] = {"depends_on": ["s01", "s02"], "depends_why": {"s01": "w-01"}}
    with pytest.raises(ValueError) as refused:
        _first_build(spec)
    assert 's02: "parallel_group": "g1"' in str(refused.value)
    assert 's03: "parallel_group"' not in str(refused.value)


def test_serial_reason_still_silences_an_old_schema_warning():
    spec = _chain()
    spec["plan_schema_version"] = 4
    rep = build_plan.parallelism_report(spec)
    assert chain_rule.width_warning(spec, rep, "s") is None
    del spec["serial_reason"]
    assert "PURE CHAIN" in chain_rule.width_warning(spec, rep, "s")


def test_direct_build_never_refuses(tmp_path):
    """rebuild_drift_guard calls build() on plans that already run."""
    build_plan.build(_chain(), tmp_path / "plan")
    assert (tmp_path / "plan" / "manifest.json").exists()


@pytest.mark.parametrize("member,outside", [("s03", "s01"), ("s01", "s03")])
def test_group_skips_a_session_linked_through_another(member, outside, capsys):
    """s01 and s03 are linked only through s02; neither may be offered to the other's group."""
    spec = _chain()
    spec["sessions"][1]["dispatch"]["depends_why"] = {"s01": "w-01: the result"}
    spec["sessions"][2]["dispatch"]["depends_why"] = {"s02": "w-02: the result"}
    by_id = {s["id"]: s for s in spec["sessions"]}
    by_id[member]["dispatch"]["parallel_group"] = "g1"
    chain_rule.check(spec, build_plan.parallelism_report(spec),
                     build_plan._session_layers(spec["sessions"]), build_plan._pcon)
    assert outside not in capsys.readouterr().err


def test_chain_rule_leaves_old_schema_alone():
    spec = _chain()
    spec["plan_schema_version"] = 8
    _first_build(spec)


def test_session_without_touches_is_named(capsys):
    spec = _chain({"s01": "src/alpha.py"})
    del spec["items"][2]["touches"]
    spec["plan_schema_version"] = 9
    chain_rule.check(spec, build_plan.parallelism_report(spec),
                     build_plan._session_layers(spec["sessions"]), build_plan._pcon)
    assert "in conflict with all others: s03" in capsys.readouterr().err


def test_group_names_sessions_that_could_join(capsys):
    spec = _chain()
    for s, deps in zip(spec["sessions"], ([], [], ["s01", "s02"])):
        s["dispatch"] = {"depends_on": deps}
    for s in spec["sessions"][:2]:
        s["dispatch"]["parallel_group"] = "g1"
    chain_rule.check(spec, build_plan.parallelism_report(spec),
                     build_plan._session_layers(spec["sessions"]), build_plan._pcon)
    assert "could join it: s03" in capsys.readouterr().err


@pytest.mark.parametrize("flags,holds_plan,refused", [
    ([], False, True), (["--rebuild"], False, True), (["--dry-run-shipping"], False, False),
    ([], True, False), (["--rebuild"], True, False),
])
def test_main_refuses_on_the_first_build_only(flags, holds_plan, refused, tmp_path, monkeypatch):
    sp = tmp_path / "spec.json"
    sp.write_text(json.dumps(_chain()))
    if holds_plan:
        build_plan.build(_chain(), tmp_path / "plan")
    monkeypatch.setattr(sys, "argv", ["build_plan.py", str(sp), str(tmp_path / "plan"), *flags])
    if refused:
        with pytest.raises(ValueError, match="PURE CHAIN refused"):
            build_plan.main()
        assert not (tmp_path / "plan").exists()
    else:
        build_plan.main()
