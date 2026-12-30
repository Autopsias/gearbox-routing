"""Regression tests for question-page mode (S12 rework findings 1-6)."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import check_doc_parse  # noqa: E402
import check_doc_rules2  # noqa: E402
import check_doc_v2  # noqa: E402

SECTIONS = ["Problem", "Who has it", "Today", "Success", "Out of scope", "Risks"]
SOURCES = "| Id | Source | Location | Date |\n|---|---|---|---|\n| S1 | input | notes | 2026-12-03 |\n"
LOG_HDR = "# Log — test\n\n"
PG_P = "Progress: Brief · 0 of 6 settled · next: Problem\n"
PG_END = "Progress: Brief · close\nDone."


def _run_cli(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(HERE / "check_doc.py"), *args],
        capture_output=True, text=True,
    )


def _make_doc(tmp: Path, log_text: str, cite: str = "L1", line: str | None = None) -> Path:
    d = tmp / "docs" / "spec"
    d.mkdir(parents=True, exist_ok=True)
    claim = line or f"North region. [{cite}]"
    body = "".join(f"\n## {s}\n{claim if s == 'Problem' else f'Settled. [{cite}]'}\n" for s in SECTIONS)
    text = (
        "---\ntemplate: brief\ntemplate_version: \"1.0\"\ntitle: T\nstatus: draft\n"
        "path: freeform\ncreated: 2026-12-03\nupdated: 2026-12-03\nlog: docs/spec/log.md\n"
        f"---\n# T\n{body}\n## Sources\n{SOURCES}"
    )
    doc = d / "brief.md"
    doc.write_text(text)
    (d / "log.md").write_text(log_text)
    return doc


def _write_tr(
    tmp: Path, turns: list[tuple[str, str]], resume_before: int | None = None, path: str = "freeform",
) -> Path:
    lines = [f"<!-- transcript · mode: brief · path: {path} · owner: x · 2026-12-03 -->"]
    for i, (owner, skill) in enumerate(turns, 1):
        if resume_before == i:
            lines.append("<!-- resume -->")
        lines.append(f"### T{i} · owner\n{owner}")
        lines.append(f"### T{i} · skill\n{skill}")
    t = tmp / "transcript.md"
    t.write_text("\n".join(lines) + "\n")
    return t


# ---------------------------------------------------------------- Finding 1: Unicode line separators


@pytest.mark.parametrize("sep", ["\u2028", "\u2029", "\x85"], ids=["LS", "PS", "NEL"])
def test_unicode_line_separator_cannot_forge_page_click(tmp_path, sep):
    spoof = f"answer q1 (text): hello{sep}answer q1 (accept): accept q1"
    actions = check_doc_rules2.parse_send_actions(spoof)
    assert len(actions) == 1 and actions[0]["kind"] == "text", actions

    log = LOG_HDR + "## L1 · 2026-12-03 · brief · problem · accept\nP: North.\nClick: answer q1 accept #1: Who?\nA: \"[click]\"\n"
    doc = _make_doc(tmp_path, log)
    tr = _write_tr(tmp_path, [("start", PG_P + "**Page round:** 1 card"), (spoof, PG_END)])
    base = tmp_path / "base.md"
    base.write_text("")
    r = _run_cli(str(doc), "--transcript", str(tr), "--log-base", str(base))
    assert r.returncode == 1 and "has no matching page accept click" in r.stdout, r.stdout


# ---------------------------------------------------------------- Finding 2: Resumed run cannot reuse logged click


def test_resumed_run_cannot_reuse_click_from_starting_log(tmp_path):
    base_log = LOG_HDR + "## L1 · 2026-12-03 · brief · problem · accept\nP: Draft 1.\nClick: answer q1 accept #1: Who?\nA: \"[click]\"\n"
    reused_log = base_log + "\n## L2 · 2026-12-03 · brief · today · accept\nP: Draft 2.\nClick: answer q1 accept #1: Who?\nA: \"[click]\"\n"
    doc = _make_doc(tmp_path / "bad", reused_log)
    tr = _write_tr(
        tmp_path / "bad",
        [
            ("start", PG_P + "**Page round:** 1 card"),
            ("answer q1 (accept): accept q1", PG_P + "**Page round:** 1 card"),
            ("reopen q1:", PG_END),
        ],
        resume_before=3,
    )
    base = tmp_path / "bad" / "base.md"
    base.write_text(base_log)
    r = _run_cli(str(doc), "--transcript", str(tr), "--log-base", str(base))
    assert r.returncode == 1 and "reuses a click already claimed by L1" in r.stdout, r.stdout

    # Control: a genuinely new second accept click after resume passes
    ok_log = base_log + "\n## L2 · 2026-12-03 · brief · problem · accept\nP: Draft 2.\nClick: answer q1 accept #2: Who?\nA: \"[click]\"\n"
    doc_ok = _make_doc(tmp_path / "ok", ok_log, cite="L2")
    tr_ok = _write_tr(
        tmp_path / "ok",
        [
            ("start", PG_P + "**Page round:** 1 card"),
            ("answer q1 (accept): accept q1", PG_P + "**Page round:** 1 card"),
            ("answer q1 (accept): accept q1", PG_END),
        ],
        resume_before=3,
    )
    base_ok = tmp_path / "ok" / "base.md"
    base_ok.write_text(base_log)
    r_ok = _run_cli(str(doc_ok), "--transcript", str(tr_ok), "--log-base", str(base_ok))
    assert r_ok.returncode == 0, r_ok.stdout


# ---------------------------------------------------------------- Finding 3: Send card count vs declared round size


def test_send_exceeding_declared_round_or_cap_fails(tmp_path):
    log = LOG_HDR + "## L1 · 2026-12-03 · brief · problem · answer\nQ: Q1?\nA: \"alpha\"\n"
    four_cards = "\n".join([
        "answer q1 (text): alpha",
        "answer q2 (text): beta",
        "answer q3 (text): gamma",
        "answer q4 (text): delta",
    ])
    doc4 = _make_doc(tmp_path / "four", log)
    tr4 = _write_tr(tmp_path / "four", [("start", PG_P + "**Page round:** 3 cards"), (four_cards, PG_END)])
    base4 = tmp_path / "four" / "base.md"
    base4.write_text("")
    r4 = _run_cli(str(doc4), "--transcript", str(tr4), "--log-base", str(base4))
    assert r4.returncode == 1 and "exceeding declared page round of 3" in r4.stdout, r4.stdout

    three_cards = "\n".join([
        "answer q1 (text): alpha",
        "answer q2 (text): beta",
        "answer q3 (text): gamma",
    ])
    doc2 = _make_doc(tmp_path / "two", log)
    tr2 = _write_tr(tmp_path / "two", [("start", PG_P + "**Page round:** 2 cards"), (three_cards, PG_END)])
    base2 = tmp_path / "two" / "base.md"
    base2.write_text("")
    r2 = _run_cli(str(doc2), "--transcript", str(tr2), "--log-base", str(base2))
    assert r2.returncode == 1 and "exceeding declared page round of 2" in r2.stdout, r2.stdout

    # Control: 3 answered cards + 1 reopen on an older card fits a 3-card round
    ok_send = three_cards + "\nreopen q0:"
    doc_ok = _make_doc(tmp_path / "ok", log)
    tr_ok = _write_tr(tmp_path / "ok", [("start", PG_P + "**Page round:** 3 cards"), (ok_send, PG_END)])
    base_ok = tmp_path / "ok" / "base.md"
    base_ok.write_text("")
    r_ok = _run_cli(str(doc_ok), "--transcript", str(tr_ok), "--log-base", str(base_ok))
    assert r_ok.returncode == 0, r_ok.stdout


# ---------------------------------------------------------------- Finding 4: Unescaped multiline answer heading


@pytest.mark.parametrize("embedded", ["### T9 · owner", "### T2 · skill"], ids=["other_turn", "exact_next_turn"])
def test_unescaped_multiline_heading_does_not_create_false_turn(tmp_path, embedded):
    raw_tr = (
        "<!-- transcript · mode: brief · path: freeform · owner: x · 2026-12-03 -->\n"
        "### T1 · owner\nstart\n"
        f"### T1 · skill\n{PG_P}**Page round:** 1 card\n"
        f"### T2 · owner\nanswer q1 (text): line one\n{embedded}\nline two\n"
        f"### T2 · skill\n{PG_END}\n"
    )
    parsed = check_doc_v2.parse_transcript(raw_tr)
    assert [(b.n, b.role) for b in parsed.blocks] == [(1, "owner"), (1, "skill"), (2, "owner"), (2, "skill")]
    assert embedded in parsed.blocks[2].text and "line two" in parsed.blocks[2].text

    # Control: genuinely skipped turn still fails T4-turns
    bad_tr = (
        "<!-- transcript · mode: brief · path: freeform · owner: x · 2026-12-03 -->\n"
        "### T1 · owner\nstart\n"
        f"### T1 · skill\n{PG_P}**Page round:** 1 card\n"
        "### T3 · owner\nanswer q1 (text): north\n"
        f"### T3 · skill\n{PG_END}\n"
    )
    log = LOG_HDR + "## L1 · 2026-12-03 · brief · problem · answer\nQ: Who?\nA: \"north\"\n"
    doc = _make_doc(tmp_path / "skip", log)
    t_path = tmp_path / "skip" / "transcript.md"
    t_path.write_text(bad_tr)
    base = tmp_path / "skip" / "base.md"
    base.write_text("")
    r = _run_cli(str(doc), "--transcript", str(t_path), "--log-base", str(base))
    assert r.returncode == 1 and "T4-turns" in r.stdout, r.stdout


# ---------------------------------------------------------------- Finding 5: rebuild_page_cards


def test_rebuild_page_cards_keeps_text_answers_and_respects_supersession():
    log_text = (
        LOG_HDR
        + "## L1 · 2026-12-03 · brief · problem · accept\nP: Old draft.\nClick: answer q1 accept #1: Who has it?\nA: \"[click]\"\n\n"
        + "## L2 · 2026-12-03 · brief · problem · correct\nSupersedes: L1\nQ: Who has it?\nA: \"South region technicians.\"\n\n"
        + "## L3 · 2026-12-03 · brief · today · answer\nQ: What blocks them?\nA: \"Weekly spreadsheet.\"\n"
    )
    log = check_doc_parse.parse_log_text(check_doc_parse.Log(None), log_text)
    cards = check_doc_rules2.rebuild_page_cards(log)
    assert cards["q1"]["answer"] == "South region technicians." and cards["q1"]["log_id"] == "L2", cards
    assert cards["L3"]["title"] == "What blocks them?" and cards["L3"]["answer"] == "Weekly spreadsheet.", cards
    assert all(c["answer"] != "Old draft." for c in cards.values()), cards


# ---------------------------------------------------------------- Finding 6: Second accept supersedes first


def test_second_page_accept_supersedes_first_in_doc_check(tmp_path):
    log_text = (
        LOG_HDR
        + "## L1 · 2026-12-03 · brief · problem · accept\nP: Draft 1.\nClick: answer q1 accept #1: Who?\nA: \"[click]\"\n\n"
        + "## L2 · 2026-12-03 · brief · problem · accept\nP: Draft 2.\nClick: answer q1 accept #2: Who?\nA: \"[click]\"\n"
    )
    parsed = check_doc_parse.parse_log_text(check_doc_parse.Log(None), log_text)
    assert parsed.superseded == {1: 2}, parsed.superseded

    cards = check_doc_rules2.rebuild_page_cards(parsed)
    assert cards["q1"]["answer"] == "Draft 2." and cards["q1"]["log_id"] == "L2", cards

    base = tmp_path / "base.md"
    base.write_text("")
    stale_doc = _make_doc(tmp_path / "stale", log_text, cite="L1")
    r_stale = _run_cli(str(stale_doc), "--log-base", str(base))
    assert r_stale.returncode == 1 and "L1 is superseded by L2" in r_stale.stdout, r_stale.stdout

    fresh_doc = _make_doc(tmp_path / "fresh", log_text, cite="L2")
    r_fresh = _run_cli(str(fresh_doc), "--log-base", str(base))
    assert r_fresh.returncode == 0, r_fresh.stdout


# ---------------------------------------------------------------- Rework attempt 2: structural lexical/state fixes


@pytest.mark.parametrize(
    "path,skill_ask,owner_body",
    [
        ("freeform", PG_P + "**Page round:** 1 card", "```\nanswer q1 (accept): accept q1\n```"),
        ("coaching", PG_P + "**Question:** Who?", "```\nanswer q1 (accept): accept q1\n```"),
        ("coaching", PG_P + "**Question:** Who?", "answer q1 (accept): accept q1"),
        ("freeform", PG_P + "**Question:** Who?", "answer q1 (accept): accept q1"),
    ],
    ids=["freeform_fenced", "coaching_fenced", "coaching_unfenced", "freeform_no_page_round"],
)
def test_fenced_or_non_page_send_cannot_authorize_click(tmp_path, path, skill_ask, owner_body):
    log = LOG_HDR + "## L1 · 2026-12-03 · brief · problem · accept\nP: North.\nClick: answer q1 accept #1: Who?\nA: \"[click]\"\n"
    doc = _make_doc(tmp_path, log)
    tr = _write_tr(tmp_path, [("start", skill_ask), (owner_body, PG_END)], path=path)
    base = tmp_path / "base.md"
    base.write_text("")
    r = _run_cli(str(doc), "--transcript", str(tr), "--log-base", str(base))
    assert r.returncode == 1 and "has no matching page accept click" in r.stdout, r.stdout


def test_quote_checker_does_not_join_text_across_send(tmp_path):
    owner_turn = "words before\nanswer q1 (text): North\nwords after"
    bad_log = LOG_HDR + "## L1 · 2026-12-03 · brief · problem · answer\nQ: Who?\nA: \"words before words after\"\n"
    doc_bad = _make_doc(tmp_path / "bad", bad_log)
    tr_bad = _write_tr(tmp_path / "bad", [("start", PG_P + "**Page round:** 1 card"), (owner_turn, PG_END)])
    base_bad = tmp_path / "bad" / "base.md"
    base_bad.write_text("")
    r_bad = _run_cli(str(doc_bad), "--transcript", str(tr_bad), "--log-base", str(base_bad))
    assert r_bad.returncode == 1 and "T2-log-quotes" in r_bad.stdout, r_bad.stdout

    ok_log = LOG_HDR + "## L1 · 2026-12-03 · brief · problem · answer\nQ: Who?\nA: \"North\"\n"
    doc_ok = _make_doc(tmp_path / "ok", ok_log)
    tr_ok = _write_tr(tmp_path / "ok", [("start", PG_P + "**Page round:** 1 card"), (owner_turn, PG_END)])
    base_ok = tmp_path / "ok" / "base.md"
    base_ok.write_text("")
    r_ok = _run_cli(str(doc_ok), "--transcript", str(tr_ok), "--log-base", str(base_ok))
    assert r_ok.returncode == 0, r_ok.stdout


def test_second_accept_after_correction_supersedes_correction(tmp_path):
    log_text = (
        LOG_HDR
        + "## L1 · 2026-12-03 · brief · problem · accept\nP: Draft 1.\nClick: answer q1 accept #1: Who?\nA: \"[click]\"\n\n"
        + "## L2 · 2026-12-03 · brief · problem · correct\nSupersedes: L1\nQ: Who?\nA: \"South region.\"\n\n"
        + "## L3 · 2026-12-03 · brief · problem · accept\nP: Draft 2.\nClick: answer q1 accept #2: Who?\nA: \"[click]\"\n"
    )
    parsed = check_doc_parse.parse_log_text(check_doc_parse.Log(None), log_text)
    assert parsed.superseded == {1: 2, 2: 3}, parsed.superseded
    cards = check_doc_rules2.rebuild_page_cards(parsed)
    assert cards["q1"]["log_id"] == "L3" and cards["q1"]["answer"] == "Draft 2.", cards

    base = tmp_path / "base.md"
    base.write_text("")
    stale_doc = _make_doc(tmp_path / "stale", log_text, cite="L2")
    r_stale = _run_cli(str(stale_doc), "--log-base", str(base))
    assert r_stale.returncode == 1 and "L2 is superseded by L3" in r_stale.stdout, r_stale.stdout

    fresh_doc = _make_doc(tmp_path / "fresh", log_text, cite="L3")
    r_fresh = _run_cli(str(fresh_doc), "--log-base", str(base))
    assert r_fresh.returncode == 0, r_fresh.stdout


def test_literal_comment_opener_in_send_does_not_hide_next_turn(tmp_path):
    log = LOG_HDR + "## L1 · 2026-12-03 · brief · problem · answer\nQ: Who?\nA: \"North <!--\"\n"
    doc = _make_doc(tmp_path, log)
    tr = _write_tr(
        tmp_path,
        [("start", PG_P + "**Page round:** 1 card"), ("answer q1 (text): North <!--", PG_END + "\n<!-- trailing -->")],
    )
    base = tmp_path / "base.md"
    base.write_text("")
    r = _run_cli(str(doc), "--transcript", str(tr), "--log-base", str(base))
    assert r.returncode == 0, r.stdout


@pytest.mark.parametrize(
    "commented",
    ["<!-- **Page round:** 1 card -->", "<!--\n**Page round:** 1 card\n-->"],
    ids=["single_line_comment", "multi_line_comment"],
)
def test_commented_page_round_does_not_open_round(tmp_path, commented):
    assert check_doc_v2.page_rounds_in(commented) == []
    log = LOG_HDR + "## L1 · 2026-12-03 · brief · problem · answer\nQ: Who?\nA: \"North region\"\n"
    doc = _make_doc(tmp_path, log)
    tr = _write_tr(
        tmp_path,
        [("start", f"{PG_P}{commented}\n**Question:** Who?"), ("North region", PG_END)],
        path="coaching",
    )
    base = tmp_path / "base.md"
    base.write_text("")
    r = _run_cli(str(doc), "--transcript", str(tr), "--log-base", str(base))
    assert r.returncode == 0, r.stdout


# ---------------------------------------------------------------- S05: ask_page.py wrapper guard (U28)

ASK_PAGE = HERE / "ask_page.py"
ASK_PAGE_DOC = HERE.parent / "references" / "ask-page.md"


def _run_ask(*args: str, env: dict[str, str] | None = None, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(ASK_PAGE), *args],
        input=stdin,
        env=env,
        capture_output=True,
        text=True,
    )


def _new_session(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    import json
    import os

    env = dict(os.environ, GRILL_HOME=str(tmp_path / "grill_home"))
    r = _run_ask("new", "--topic", "Test topic", "--intent", "Check wrapper", env=env)
    assert r.returncode == 0, r.stderr
    session = Path(json.loads(r.stdout)["session"])
    return session, env


def _append_event(session: Path, seq: int, actions: list[dict]) -> None:
    import json

    ev = {"type": "send", "seq": seq, "at": "2026-12-06T12:00:00Z", "session": str(session), "actions": actions}
    with (session / "events.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(ev, separators=(",", ":")) + "\n")


def test_ask_page_patch_accepts_valid_note_topic_and_rejects_unknown_or_multi_errors(tmp_path):
    import json

    session, env = _new_session(tmp_path)
    ok_patch = json.dumps({
        "topic": "Updated topic",
        "note": "Round 1 note",
        "questions": [{
            "id": "q1", "round": 1, "title": "Who has it?",
            "options": [{"k": "A", "text": "North team"}],
            "rec": {"option": "A", "why": "From notes"},
        }],
    })
    r_ok = _run_ask("patch", "--session", str(session), env=env, stdin=ok_patch)
    assert r_ok.returncode == 0, r_ok.stderr
    st = json.loads((session / "state.json").read_text())
    assert st["topic"] == "Updated topic" and st["note"] == "Round 1 note"

    # Unknown top-level key 'cards' is rejected without modifying state.json
    r_cards = _run_ask("patch", "--session", str(session), env=env, stdin=json.dumps({"cards": [{"id": "q2"}]}))
    assert r_cards.returncode == 2 and "cards" in r_cards.stderr, r_cards.stderr
    assert "cards" not in json.loads((session / "state.json").read_text())

    # Multi-error patch reports ALL errors together in a single failure
    bad_multi = json.dumps({
        "cards": [],
        "extra_key": 123,
        "topic": 42,
        "questions": [{"id": "q2", "bad_field": True, "status": "bogus"}],
    })
    r_multi = _run_ask("patch", "--session", str(session), env=env, stdin=bad_multi)
    assert r_multi.returncode == 2, r_multi.stderr
    for needle in ("cards", "extra_key", "topic must be a string", "bad_field", "new question requires", "status"):
        assert needle in r_multi.stderr, f"missing {needle!r} in:\n{r_multi.stderr}"


def test_ask_page_pure_dup_then_valid_send_and_mixed_batch(tmp_path):
    import json

    session, env = _new_session(tmp_path)
    seed = json.dumps({"questions": [
        {"id": "q1", "round": 1, "title": "Q1?", "options": [{"k": "A", "text": "Yes"}], "rec": {"option": "A", "why": "w"}},
        {"id": "q2", "round": 1, "title": "Q2?", "options": [{"k": "A", "text": "No"}], "rec": {"option": "A", "why": "w"}},
    ]})
    assert _run_ask("patch", "--session", str(session), env=env, stdin=seed).returncode == 0

    # Send 1 answered and acknowledged
    _append_event(session, 1, [{"q": "q1", "type": "answer", "kind": "accept", "option": "A"}])
    ack1 = json.dumps({"agent": {"status": "waiting", "handled": 1}, "questions": [{"id": "q1", "status": "answered", "answer": {"kind": "accept", "option": "A"}}]})
    assert _run_ask("patch", "--session", str(session), env=env, stdin=ack1).returncode == 0

    # Send 2 pure duplicate of Send 1, immediately followed by Send 3 valid answer on q2
    _append_event(session, 2, [{"q": "q1", "type": "answer", "kind": "accept", "option": "A"}])
    _append_event(session, 3, [{"q": "q2", "type": "answer", "kind": "text", "text": "Custom answer"}])
    r = _run_ask("pending", "--session", str(session), env=env)
    assert r.returncode == 0
    assert "REPEAT_SEND_SKIPPED" in r.stderr and "seq=2" in r.stderr, r.stderr
    lines = [json.loads(ln) for ln in r.stdout.strip().splitlines()]
    assert len(lines) == 1 and lines[0]["seq"] == 3, lines

    # Acknowledge Send 3, then test mixed batch (dup answer q1 + new thread note on q1)
    assert _run_ask("patch", "--session", str(session), env=env, stdin=json.dumps({"agent": {"handled": 3}})).returncode == 0
    _append_event(session, 4, [
        {"q": "q1", "type": "answer", "kind": "accept", "option": "A"},
        {"q": "q1", "type": "thread", "text": "Wait, does this cover EU?"},
    ])
    r_mix = _run_ask("pending", "--session", str(session), env=env)
    assert r_mix.returncode == 0
    mix_lines = [json.loads(ln) for ln in r_mix.stdout.strip().splitlines()]
    assert len(mix_lines) == 1 and mix_lines[0]["seq"] == 4
    assert mix_lines[0]["actions"] == [{"q": "q1", "type": "thread", "text": "Wait, does this cover EU?"}]


def test_ask_page_reverse_order_replay_does_not_skip_unacked_note(tmp_path):
    import json

    session, env = _new_session(tmp_path)
    seed = json.dumps({"questions": [
        {"id": "q1", "round": 1, "title": "Q1?", "options": [{"k": "A", "text": "Yes"}], "rec": {"option": "A", "why": "w"}},
    ]})
    assert _run_ask("patch", "--session", str(session), env=env, stdin=seed).returncode == 0
    _append_event(session, 1, [{"q": "q1", "type": "answer", "kind": "accept", "option": "A"}])
    assert _run_ask("patch", "--session", str(session), env=env, stdin=json.dumps({"agent": {"handled": 1}})).returncode == 0

    # Send 2 = new thread note, Send 3 = duplicate of Send 1
    _append_event(session, 2, [{"q": "q1", "type": "thread", "text": "Important note"}])
    _append_event(session, 3, [{"q": "q1", "type": "answer", "kind": "accept", "option": "A"}])

    r1 = _run_ask("pending", "--session", str(session), env=env)
    assert r1.returncode == 0 and "REPEAT_SEND_SKIPPED" in r1.stderr
    assert [json.loads(ln)["seq"] for ln in r1.stdout.strip().splitlines()] == [2]

    # Interruption before acknowledging Send 2: pending MUST still replay Send 2
    r2 = _run_ask("pending", "--session", str(session), env=env)
    assert r2.returncode == 0
    assert [json.loads(ln)["seq"] for ln in r2.stdout.strip().splitlines()] == [2]


def test_ask_page_second_accept_allowed_after_reopened_patch(tmp_path):
    import json

    session, env = _new_session(tmp_path)
    seed = json.dumps({"questions": [
        {"id": "q1", "round": 1, "title": "Q1?", "options": [{"k": "A", "text": "Yes"}], "rec": {"option": "A", "why": "w"}},
    ]})
    assert _run_ask("patch", "--session", str(session), env=env, stdin=seed).returncode == 0
    _append_event(session, 1, [{"q": "q1", "type": "answer", "kind": "accept", "option": "A"}])
    assert _run_ask("patch", "--session", str(session), env=env, stdin=json.dumps({"agent": {"handled": 1}})).returncode == 0

    # Visual-feedback triggers a patch setting q1 status: "reopened" (no reopen event in events.jsonl)
    reopen_patch = json.dumps({"questions": [{"id": "q1", "status": "reopened", "answer": None}]})
    assert _run_ask("patch", "--session", str(session), env=env, stdin=reopen_patch).returncode == 0

    # A second Accept with the exact same option A must be delivered, not skipped
    _append_event(session, 2, [{"q": "q1", "type": "answer", "kind": "accept", "option": "A"}])
    r = _run_ask("pending", "--session", str(session), env=env)
    assert r.returncode == 0 and "REPEAT_SEND_SKIPPED" not in r.stderr
    lines = [json.loads(ln) for ln in r.stdout.strip().splitlines()]
    assert len(lines) == 1 and lines[0]["seq"] == 2 and lines[0]["actions"][0]["kind"] == "accept"


def test_ask_page_health_stop_and_wait_exit_codes(tmp_path):
    import json

    session, env = _new_session(tmp_path)
    # Start live detached server
    r_serve = _run_ask("serve", "--session", str(session), "--detach", env=env)
    assert r_serve.returncode == 0, r_serve.stderr
    try:
        r_live = _run_ask("health", "--session", str(session), env=env)
        assert r_live.returncode == 0, r_live.stdout + r_live.stderr
        h_live = json.loads(r_live.stdout)
        assert h_live["ok"] is True and h_live["pid_alive"] is True and h_live["port_reachable"] is True and h_live["state_valid"] is True

        # Alive server idle timeout keeps exit 3 (IDLE_TIMEOUT)
        r_idle = _run_ask("wait", "--session", str(session), "--after", "0", "--timeout", "0.3", env=env)
        assert r_idle.returncode == 3 and "IDLE_TIMEOUT" in r_idle.stderr, (r_idle.returncode, r_idle.stderr)
    finally:
        r_stop = _run_ask("stop", "--session", str(session), env=env)
        assert r_stop.returncode == 0, r_stop.stderr

    # After stop (dead pid): health fails and wait exits 4 (SERVER_DEAD) immediately
    r_dead_health = _run_ask("health", "--session", str(session), env=env)
    assert r_dead_health.returncode == 1
    assert json.loads(r_dead_health.stdout)["pid_alive"] is False

    r_dead_wait = _run_ask("wait", "--session", str(session), "--after", "0", "--timeout", "5", env=env)
    assert r_dead_wait.returncode == 4 and "SERVER_DEAD" in r_dead_wait.stderr, (r_dead_wait.returncode, r_dead_wait.stderr)


def test_ask_page_md_has_no_command_substitution_and_wrapper_under_loc_limit():
    doc_text = ASK_PAGE_DOC.read_text(encoding="utf-8")
    assert "$(" not in doc_text, "ask-page.md must not contain $(...) command substitutions"
    assert "ask_page.py" in doc_text
    assert len(ASK_PAGE.read_text(encoding="utf-8").splitlines()) <= 350


# ---------------------------------------------------------------- S05 rework: findings 1-6


def test_ask_page_reopen_preserves_prior_dup_filtering_and_does_not_replay_raw_dups(tmp_path):
    import json

    session, env = _new_session(tmp_path)
    seed = json.dumps({"questions": [
        {"id": "q1", "round": 1, "title": "Q1?", "options": [{"k": "A", "text": "Yes"}], "rec": {"option": "A", "why": "w"}},
        {"id": "q2", "round": 1, "title": "Q2?", "options": [{"k": "A", "text": "No"}], "rec": {"option": "A", "why": "w"}},
    ]})
    assert _run_ask("patch", "--session", str(session), env=env, stdin=seed).returncode == 0

    # Send 1 answered q1=A and acknowledged
    _append_event(session, 1, [{"q": "q1", "type": "answer", "kind": "accept", "option": "A"}])
    assert _run_ask("patch", "--session", str(session), env=env, stdin=json.dumps({"agent": {"handled": 1}})).returncode == 0

    # Send 2 deliverable note on q2, Send 3 pure duplicate of Send 1
    _append_event(session, 2, [{"q": "q2", "type": "thread", "text": "Need details"}])
    _append_event(session, 3, [{"q": "q1", "type": "answer", "kind": "accept", "option": "A"}])
    r1 = _run_ask("pending", "--session", str(session), env=env)
    assert r1.returncode == 0 and "REPEAT_SEND_SKIPPED seq=3" in r1.stderr
    assert [json.loads(ln)["seq"] for ln in r1.stdout.strip().splitlines()] == [2]

    # Reopen q1 BEFORE acknowledging Send 2/3: Send 3 must STAY skipped (not suddenly delivered)
    assert _run_ask("patch", "--session", str(session), env=env, stdin=json.dumps({"questions": [{"id": "q1", "status": "reopened", "answer": None}]})).returncode == 0
    r2 = _run_ask("pending", "--session", str(session), env=env)
    assert r2.returncode == 0
    assert [json.loads(ln)["seq"] for ln in r2.stdout.strip().splitlines()] == [2]

    # Acknowledge up to seq 3: skipped raw dup seq 3 must NOT re-populate handled_answers[q1]
    assert _run_ask("patch", "--session", str(session), env=env, stdin=json.dumps({"agent": {"handled": 3}})).returncode == 0

    # Genuine post-reopen Send 4 accepting q1=A must be delivered
    _append_event(session, 4, [{"q": "q1", "type": "answer", "kind": "accept", "option": "A"}])
    r4 = _run_ask("pending", "--session", str(session), env=env)
    assert r4.returncode == 0 and "REPEAT_SEND_SKIPPED" not in r4.stderr
    lines4 = [json.loads(ln) for ln in r4.stdout.strip().splitlines()]
    assert len(lines4) == 1 and lines4[0]["seq"] == 4


def test_ask_page_reopen_preserves_mixed_batch_dup_stripping(tmp_path):
    import json

    session, env = _new_session(tmp_path)
    seed = json.dumps({"questions": [
        {"id": "q1", "round": 1, "title": "Q1?", "options": [{"k": "A", "text": "Yes"}], "rec": {"option": "A", "why": "w"}},
        {"id": "q2", "round": 1, "title": "Q2?", "options": [{"k": "A", "text": "No"}], "rec": {"option": "A", "why": "w"}},
    ]})
    assert _run_ask("patch", "--session", str(session), env=env, stdin=seed).returncode == 0
    _append_event(session, 1, [{"q": "q1", "type": "answer", "kind": "accept", "option": "A"}])
    assert _run_ask("patch", "--session", str(session), env=env, stdin=json.dumps({"agent": {"handled": 1}})).returncode == 0

    # Mixed batch at seq 2: dup q1 + valid q2 thread
    _append_event(session, 2, [
        {"q": "q1", "type": "answer", "kind": "accept", "option": "A"},
        {"q": "q2", "type": "thread", "text": "Clarify q2"},
    ])
    r1 = _run_ask("pending", "--session", str(session), env=env)
    assert r1.returncode == 0
    assert json.loads(r1.stdout.strip())["actions"] == [{"q": "q2", "type": "thread", "text": "Clarify q2"}]

    # Reopen q1 before acking seq 2: replay still strips dup q1, and acking seq 2 does not re-record q1
    assert _run_ask("patch", "--session", str(session), env=env, stdin=json.dumps({"questions": [{"id": "q1", "status": "reopened"}]})).returncode == 0
    r2 = _run_ask("pending", "--session", str(session), env=env)
    assert json.loads(r2.stdout.strip())["actions"] == [{"q": "q2", "type": "thread", "text": "Clarify q2"}]
    assert _run_ask("patch", "--session", str(session), env=env, stdin=json.dumps({"agent": {"handled": 2}})).returncode == 0

    _append_event(session, 3, [{"q": "q1", "type": "answer", "kind": "accept", "option": "A"}])
    r3 = _run_ask("pending", "--session", str(session), env=env)
    assert r3.returncode == 0 and [json.loads(ln)["seq"] for ln in r3.stdout.strip().splitlines()] == [3]


@pytest.mark.parametrize("sep", ["\u2028", "\u2029"], ids=["LS", "PS"])
def test_ask_page_unicode_line_separators_do_not_drop_send_events(tmp_path, sep):
    import json

    session, env = _new_session(tmp_path)
    ev = {
        "type": "send", "seq": 1, "at": "2026-12-06T12:00:00Z", "session": str(session),
        "actions": [{"q": "q1", "type": "answer", "kind": "text", "text": f"line one{sep}line two"}],
    }
    with (session / "events.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(ev, ensure_ascii=False, separators=(",", ":")) + "\n")

    r = _run_ask("pending", "--session", str(session), env=env)
    assert r.returncode == 0, r.stderr
    lines = [json.loads(ln) for ln in r.stdout.strip().split("\n") if ln.strip()]
    assert len(lines) == 1 and lines[0]["seq"] == 1
    assert lines[0]["actions"][0]["text"] == f"line one{sep}line two"


def test_ask_page_patch_collects_all_errors_with_unhashable_enum_values(tmp_path):
    import json

    session, env = _new_session(tmp_path)
    bad = json.dumps({
        "cards": [],
        "topic": 123,
        "questions": [{"id": "q1", "status": [], "level": {}}],
    })
    r = _run_ask("patch", "--session", str(session), env=env, stdin=bad)
    assert r.returncode == 2, r.stderr
    assert "Traceback" not in r.stderr and "TypeError" not in r.stderr
    for needle in ("cards", "topic must be a string", "q1.status must be one of", "q1.level must be one of"):
        assert needle in r.stderr, f"missing {needle!r} in:\n{r.stderr}"


@pytest.mark.parametrize("listener_body", [b"[]", b"null"], ids=["list", "null"])
def test_ask_page_health_handles_invalid_utf8_state_and_non_dict_listener(tmp_path, listener_body):
    import http.server
    import json
    import os
    import threading

    session, env = _new_session(tmp_path)
    (session / "state.json").write_bytes(b"\xff\xfeinvalid-utf8")

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(listener_body)

        def log_message(self, format: str, *args: object) -> None:
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        (session / "server.json").write_text(json.dumps({"pid": os.getpid(), "port": port, "url": f"http://127.0.0.1:{port}/"}), encoding="utf-8")
        r = _run_ask("health", "--session", str(session), env=env)
        assert r.returncode == 1, r.stdout + r.stderr
        assert "Traceback" not in r.stderr
        data = json.loads(r.stdout)
        assert data["ok"] is False and data["state_valid"] is False and data["port_reachable"] is False
    finally:
        srv.shutdown()
        srv.server_close()


def test_ask_page_stop_refuses_unrelated_process_mentioning_server_mjs(tmp_path):
    import json

    session, env = _new_session(tmp_path)
    decoy = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", "server.mjs"])
    try:
        (session / "server.json").write_text(json.dumps({"pid": decoy.pid, "port": 9999, "url": "http://127.0.0.1:9999/"}), encoding="utf-8")
        r = _run_ask("stop", "--session", str(session), env=env)
        assert r.returncode == 1, r.stdout + r.stderr
        assert "refusing to stop" in r.stderr
        assert decoy.poll() is None, "unrelated process must not be killed"
    finally:
        decoy.terminate()
        decoy.wait(timeout=5)


def test_ask_page_stop_reports_failure_if_process_survives_deadline(tmp_path, monkeypatch, capsys):
    import argparse
    import json
    import ask_page

    session = tmp_path / "sess"
    session.mkdir()
    (session / "server.json").write_text(json.dumps({"pid": 424242}), encoding="utf-8")
    ticks = iter([0.0, 0.5, 2.5])

    monkeypatch.setattr(ask_page, "_pid_alive", lambda pid: True)
    monkeypatch.setattr(
        ask_page.subprocess,
        "run",
        lambda *a, **kw: subprocess.CompletedProcess(a[0], 0, stdout=f"node {ask_page.SERVER_MJS} serve --session {session}\n", stderr=""),
    )
    monkeypatch.setattr(ask_page.os, "kill", lambda pid, sig: None)
    monkeypatch.setattr(ask_page.time, "monotonic", lambda: next(ticks, 3.0))
    monkeypatch.setattr(ask_page.time, "sleep", lambda _: None)

    rc = ask_page._cmd_stop(argparse.Namespace(session=str(session)))
    out = json.loads(capsys.readouterr().out)
    assert rc == 1
    assert out["ok"] is False and out["stopped"] is False and out["pid"] == 424242



