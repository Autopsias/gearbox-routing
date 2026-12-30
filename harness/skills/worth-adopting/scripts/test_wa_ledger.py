import collections
import io
import os
import shutil
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))
import wa_ledger as ledger  # noqa: E402

LONG = "x" * 3000


def row(date, source, decision="none needed", result="none needed", verdicts="DROP 1"):
    return "| %s | %s | Author | https://e.x/%s | %s | big | `r.md` | %s | %s |" % (
        date, source, date, verdicts, decision, result)


def make(tmp_path):
    """A ledger folder: one file per row, one file per override under overrides/."""
    d = tmp_path / "ledger"
    (d / "overrides").mkdir(parents=True, exist_ok=True)
    (d / "README.md").write_text("# Sources already judged\n", encoding="utf-8")   # not a row: skipped
    for n, line in enumerate([
        row("2026-09-01", "closed one", "built 2026-09-02", "due 2026-09-10: count. Ran 2026-09-10: 3 of 4, closed"),
        row("2026-09-02", "past due", "built 2026-09-03", "due 2026-09-20: count it " + LONG),
        row("2026-09-03", "pipes", verdicts="ADOPT 1 (a | b) · DROP 2"),
        row("2026-09-03", "shut later", "planned", "open Closed 2026-09-13: the plan landed " + "y" * 300),
        row("2026-09-03", "new due", "built", "open: count it. Checked 2026-09-10: still open. Due 2026-12-08: re-count"),
        row("2026-09-04", "retro of 2026-09-01", "approved", "no measurement defined"),
        row("2026-09-05", "still open", "built 2026-09-06", "open"),
        row("2026-09-05", "undecided", "open", "none needed"),
        row("2026-09-09", "later row"),
    ]):
        (d / ("%s-%02d.md" % (line[2:12], n))).write_text(line + "\n", encoding="utf-8")
    (d / "overrides" / "2026-09-06-a.md").write_text(
        '- 2026-09-06 · A · the run said: x · the owner said: "y" · absorbed 2026-09-07\n', encoding="utf-8")
    (d / "overrides" / "2026-09-08-b.md").write_text(
        '- 2026-09-08 · B · the run said: x · the owner said: "z"\n', encoding="utf-8")
    return str(d)


def body(folder):
    """Every file of the ledger folder, joined, to check what a write changed."""
    out = []
    for root, _, names in sorted(os.walk(folder)):
        out += [open(os.path.join(root, n), encoding="utf-8").read() for n in sorted(names)]
    return "".join(out)


def run(path, *args, stdin=""):
    old_in, old_out = sys.stdin, sys.stdout
    sys.stdin, sys.stdout = io.StringIO(stdin), io.StringIO()
    try:
        ledger.main(["--ledger", path, *args])
        return sys.stdout.getvalue()
    finally:
        sys.stdin, sys.stdout = old_in, old_out


def test_cells_keep_a_pipe_inside_verdicts(tmp_path):
    out = run(make(tmp_path), "row", "pipes", "--field", "verdicts")
    assert out.strip() == "verdicts: ADOPT 1 (a | b) · DROP 2"


def test_row_prints_one_cell_in_full_and_lists_stay_short(tmp_path):
    p = make(tmp_path)
    assert LONG in run(p, "row", "past due", "--field", "result")       # nothing cut
    listed = run(p, "find", "past due") + run(p, "open", "--today", "2026-11-17")
    assert LONG not in listed and all(len(line) <= ledger.LINE_CAP for line in listed.split("\n"))


@pytest.mark.parametrize("source,shown", [("past due", True), ("still open", True), ("undecided", True),
                                          ("closed one", False), ("retro", False),
                                          ("shut later", False), ("new due", False)])
def test_open_tells_open_from_closed(tmp_path, source, shown):
    assert (source in run(make(tmp_path), "open", "--today", "2026-11-17")) is shown


def test_open_waits_for_the_due_date(tmp_path):
    assert "past due" not in run(make(tmp_path), "open", "--today", "2026-09-19")


def test_overrides_hide_absorbed_lines(tmp_path):
    p = make(tmp_path)
    assert run(p, "overrides").count("- 2026") == 1 and run(p, "overrides", "--all").count("- 2026") == 2
    with pytest.raises(SystemExit):
        run(p, "absorb", " A ", "edit 1")                                # A is absorbed already: no open match
    run(p, "absorb", " B ", "edit 1", "--today", "2026-09-20")
    assert "no override" in run(p, "overrides")
    assert 'the owner said: "z" · absorbed 2026-09-20 (edit 1)' in body(p)


def test_row_refuses_an_ambiguous_match(tmp_path):
    with pytest.raises(SystemExit):
        run(make(tmp_path), "row", "2026-09")
    # a full date names its own row, also when another row's source cites that date
    assert run(make(tmp_path), "row", "2026-09-01", "--field", "source").strip() == "source: closed one"


def test_writes_land_in_their_own_files(tmp_path):
    p = make(tmp_path)
    run(p, "add-row", stdin=row("2026-09-10", "New row!") + "\n")
    run(p, "add-override", '- 2026-09-11 · C · the run said: x · the owner said: "w"')
    run(p, "note", "still open", "Checked 2026-09-12: done, closed.")
    assert open(os.path.join(p, "2026-09-10-new-row.md"), encoding="utf-8").read() == row("2026-09-10", "New row!") + "\n"
    assert "the owner said: \"w\"" in open(os.path.join(p, "overrides", "2026-09-11-c.md"), encoding="utf-8").read()
    run(p, "add-row", stdin=row("2026-09-10", "new row", verdicts="DROP 2"))   # same name, other row: -2
    assert os.path.exists(os.path.join(p, "2026-09-10-new-row-2.md"))
    still = run(p, "open", "--today", "2026-11-17")
    assert "still open" not in still and "undecided" in still          # a result note closes a result, not a decision
    run(p, "note", "undecided", "planned (plan x)", "--field", "decision")
    assert "undecided" not in run(p, "open", "--today", "2026-11-17")
    assert "| planned (plan x) | none needed |" in body(p)   # "open" replaced, result kept
    run(p, "note", "undecided", "built 2026-09-21", "--field", "decision")
    assert "| planned (plan x) · built 2026-09-21 |" in body(p)   # two notes stay apart


def test_row_file_takes_the_report_name():
    c = ledger.cells(row("2026-09-10", "A Long Title").replace("`r.md`", "`docs/worth-adopting/2026-09-10-short.md`"))
    assert ledger.row_base(c) == "2026-09-10-short"
    assert ledger.row_base(ledger.cells(row("2026-09-10", "A Long Title"))) == "2026-09-10-a-long-title"


def test_add_row_works_on_a_ledger_with_no_row_yet(tmp_path):
    p = str(tmp_path / "ledger")                                       # the folder does not exist yet
    run(p, "add-row", stdin=row("2026-09-10", "first row"))
    assert run(p, "row", "first row", "--field", "source").strip() == "source: first row"


def test_reads_refuse_a_missing_folder_and_a_broken_row_file(tmp_path):
    with pytest.raises(SystemExit):
        run(str(tmp_path / "nowhere"), "find", ".")
    p = make(tmp_path)
    open(os.path.join(p, "2026-09-12-conflict.md"), "w", encoding="utf-8").write("<<<<<<< HEAD\n" + row("2026-09-12", "x"))
    with pytest.raises(SystemExit):
        run(p, "find", ".")


@pytest.mark.parametrize("bad", ["not a row", "| 2026-09-10 | too | few | cells |", "| a |\n| b |",
                                 row("2026-09-10", "no verdict", verdicts="0 / 2 / 0 / 20"),
                                 row("2026-09-10", "repo name", verdicts="your-private-harness")])
def test_add_row_refuses_a_bad_row(tmp_path, bad):
    p = make(tmp_path)
    before = body(p)
    with pytest.raises((SystemExit, ValueError)):
        run(p, "add-row", stdin=bad)
    assert body(p) == before


def test_retro_due_counts_rows_and_live_overrides(tmp_path):
    p = make(tmp_path)
    out = run(p, "retro-due")
    assert "rows after the last retro: 3" in out and "not absorbed: 1" in out and "Enough" not in out
    assert "same-day rows" not in out
    listed = run(p, "retro-due", "--list")
    assert "still open" in listed and "undecided" in listed and "closed one" not in listed


@pytest.mark.planted("skills/worth-adopting/scripts/wa_ledger.py", 'c["date"] == last and not', 'c["date"] > last and not')
def test_retro_due_warns_on_same_day_non_retro_rows(tmp_path):
    p = make(tmp_path)
    run(p, "add-row", stdin=row("2026-09-04", "Same day after retro") + "\n")
    out = run(p, "retro-due")
    assert "rows after the last retro: 3" in out
    assert "(check order vs retro): 2026-09-04-same-day-after-retro.md" in out


COVERED = "\n## Read coverage\n\n| Part | Files read | Files unread |\n|---|---|---|\n| repo-a | 12 | 0 |\n"
FILLED = "## Above the target\n\n- example-project: the same check — TRIAL\n\n## Drop challenge\n\n- none: no DROP\n\n## Principles\n\n- none: the source argues no principle\n" + COVERED


FULL_SIZE = "\n## At full size\n\n- **Every past bug** — same question: %s — %s\n"


@pytest.mark.parametrize("report,source,ok,verdicts", [
    (FILLED, "a source", True, "DROP 1"),
    (FILLED.replace(COVERED, ""), "a source", False, "DROP 1"),                       # no read-coverage table
    (FILLED.replace("| 12 | 0 |", "| 2 | README.md, ref.md |"), "a source", False, "DROP 1"),   # files unread
    (FILLED.replace("| 12 | 0 |", "| 2 | README.md, ref.md |"), "a source", True, "provisional: DROP 1"),
    (FILLED.replace("| repo-a | 12 | 0 |", "| <repo> | <n> | <0> |"), "a source", False, "DROP 1"),  # template row
    (None, "a source", False, "DROP 1"),                                          # no report file yet
    (FILLED.replace("## Principles", "## Other"), "a source", False, "DROP 1"),   # section missing
    (FILLED.replace("- example-project: the same check — TRIAL", "- <where else the idea applies>"), "a source", False, "DROP 1"),
    (FILLED.replace("- example-project: the same check — TRIAL", ""), "a source", False, "DROP 1"),   # empty section
    (FILLED.replace("## Drop challenge", "## Other"), "a source", False, "DROP 1"),   # drop challenge missing
    (None, "retro", True, "DROP 1"),                                              # a retro row has no report to check
])
@pytest.mark.parametrize("ticks", [True, False])                       # a plain path is checked too
def test_add_row_refuses_a_report_that_skips_the_big_picture(tmp_path, report, source, ok, verdicts, ticks):
    d = tmp_path / "docs" / "worth-adopting"
    d.mkdir(parents=True)
    p = str(d / "ledger")
    shutil.copytree(make(tmp_path), p)
    if report is not None:
        (d / "r.md").write_text(report + FULL_SIZE % ("yes", "DROP"), encoding="utf-8")
    new = row("2026-09-10", source, verdicts=verdicts).replace("`r.md`", "`docs/worth-adopting/r.md`" if ticks else "docs/worth-adopting/r.md")
    if ok:
        run(p, "add-row", stdin=new)
        assert new in body(p)
    else:
        before = body(p)
        with pytest.raises(SystemExit):
            run(p, "add-row", stdin=new)
        assert body(p) == before


def test_an_idea_is_not_dropped_after_a_test_of_a_smaller_question(tmp_path):
    """2026-12-27: "look at every past bug" was dropped after a test of six old checks; the owner took it back."""
    (tmp_path / "docs" / "worth-adopting").mkdir(parents=True)
    ledger_path = str(tmp_path / "docs" / "worth-adopting" / "ledger")
    checked = {"source": "a source", "report": "docs/worth-adopting/r.md", "verdicts": "DROP 1"}

    def check(section):
        (tmp_path / "docs" / "worth-adopting" / "r.md").write_text(FILLED + section, encoding="utf-8")
        ledger.check_big_picture(checked, ledger_path)

    check(FULL_SIZE % ("yes", "DROP"))
    check(FULL_SIZE % ("no", "TRIAL"))
    with pytest.raises(SystemExit, match="not tested itself"):
        check(FULL_SIZE % ("no", "DROP"))
    with pytest.raises(SystemExit, match="At full size"):
        check("")


LIVE_LEDGER = os.path.join(os.path.dirname(__file__), "..", "..", "..", "docs", "worth-adopting", "ledger")
# The public export carries this test but not the ledger.
needs_ledger = pytest.mark.skipif(not os.path.exists(LIVE_LEDGER), reason="no live ledger in this checkout")


@needs_ledger
def test_live_ledger_has_no_duplicate_date_source_rows():
    pairs = ledger.rows(LIVE_LEDGER)
    data = [ledger.cells(ln) for _, ln in pairs]
    keys = collections.Counter((c["date"], c["source"], c["author"], c["url"]) for c in data)

    assert data
    assert [key for key, n in keys.items() if n > 1] == []
    assert [c["date"] for c in data if not ledger.VERDICT_WORD.search(c["verdicts"])] == []
    assert "run 2026-11-11/12" in ledger.match_one(pairs, "2026-11-10")[1]
    assert all(os.path.basename(path).startswith(c["date"] + "-") for (path, _), c in zip(pairs, data))


@needs_ledger
def test_note_updates_2026_11_10_on_live_ledger_copy(tmp_path):
    p = str(tmp_path / "ledger")
    shutil.copytree(LIVE_LEDGER, p)
    before = dict(ledger.rows(p))
    path, line = ledger.match_one(list(before.items()), "2026-11-10")

    run(p, "note", "2026-11-10", "dry-run-probe")  # a non-zero exit would raise SystemExit

    after = dict(ledger.rows(p))
    assert {k: v for k, v in after.items() if k != path} == {k: v for k, v in before.items() if k != path}
    old, new = ledger.cells(line), ledger.cells(after[path])
    assert new == {**old, "result": old["result"] + " · dry-run-probe"}


def test_match_one_takes_the_date_and_source_form_it_lists():
    # the "N rows match" listing prints "date | source"; that text must select the row
    row = "| %s | %s | someone | https://example.test/%s | v | n | r | open | open |"
    lines = [row % ("2026-11-17", "How the team thinks (post)", "a"),
             row % ("2026-11-17", "Another post", "b")]

    pairs = list(enumerate(lines))
    assert ledger.match_one(pairs, "2026-11-17 | How the team")[1] == lines[0]
    assert ledger.match_one(pairs, "another post")[1] == lines[1]
    with pytest.raises(SystemExit):
        ledger.match_one(pairs, "2026-11-17")


def test_add_row_refuses_duplicate_date_source_author_url(tmp_path):
    p = make(tmp_path)
    dup = row("2026-09-05", "Beta tool", verdicts="DROP 1")
    run(p, "add-row", stdin=dup)
    before = body(p)
    with pytest.raises(SystemExit):
        run(p, "add-row", stdin=dup)
    assert body(p) == before
    # a different date for the same source is allowed
    run(p, "add-row", stdin=row("2026-09-06", "Beta tool", verdicts="DROP 1"))
    assert "2026-09-06 | Beta tool" in body(p)


def test_note_refuses_duplicate_checked_or_closed_unless_forced(tmp_path):
    p = make(tmp_path)
    # First Checked note on an open/due row succeeds
    run(p, "note", "past due", "Checked 2026-12-09: still waiting on trial.")
    before = body(p)
    # Second Checked note with the same date is refused (exit 2) and leaves the file unchanged
    with pytest.raises(SystemExit) as exc:
        run(p, "note", "past due", "Checked 2026-12-09: duplicate check.")
    assert exc.value.code == 2 and body(p) == before
    # Checked note on an already-closed row is refused even on a different date
    with pytest.raises(SystemExit) as exc2:
        run(p, "note", "closed one", "Checked 2026-12-10: late check.")
    assert exc2.value.code == 2 and body(p) == before
    # --force overrides both guards; non-Checked and --field decision notes stay unaffected
    run(p, "note", "past due", "Checked 2026-12-09: forced update, closed.", "--force")
    run(p, "note", "past due", "Checked 2026-12-10: post-close correction.", "--force")
    run(p, "note", "closed one", "extra context note")
    run(p, "note", "undecided", "Checked 2026-12-09: decision note", "--field", "decision")
    text = body(p)
    assert "forced update, closed. · Checked 2026-12-10: post-close correction." in text
    assert "extra context note" in text and "Checked 2026-12-09: decision note" in text


def test_note_reads_stdin_and_preserves_shell_metacharacters(tmp_path):
    p = make(tmp_path)
    raw = "Checked 2026-12-09: `feedback.md`, $HOME, *glob*.\nSecond line; closed.\n"
    run(p, "note", "still open", "-", stdin=raw)
    got = run(p, "row", "still open", "--field", "result").strip()
    assert got == "result: Checked 2026-12-09: `feedback.md`, $HOME, *glob*. Second line; closed."
    assert "| still open |" not in run(p, "open", "--today", "2026-12-09")

    run(p, "note", "undecided", "-", "--field", "decision", stdin="planned (`plan-x`)\n")
    assert run(p, "row", "undecided", "--field", "decision").strip() == "decision: planned (`plan-x`)"

    before = body(p)
    with pytest.raises(SystemExit):
        run(p, "note", "still open", "-", stdin="   \n\t  ")
    assert body(p) == before
