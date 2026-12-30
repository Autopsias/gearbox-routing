"""diagnose_ledger.py's record format and its readers, on their own.

Split out of test_diagnose.py (s07 rework round 3) at the 800-line test bound, along
the seam diagnose_ledger.py already draws: that file answers WHETHER and HOW OFTEN a
diagnosis may run, and the ledger is what it answers from. collect_left_behind.py
stands on read_ledger()/finished_runs()/abandoned_runs() from here, so a row this
file gets wrong is a dashboard row that is wrong too.

The record-format group at the end is review round 2's findings 2, 3 and 4: the
ledger is BYTES, one record per `\n`, decoded per record. Each of those tests fails
on the code that shipped before it.

`box` comes from diagnose_fakes.py as a plugin, never an import: a test takes it as
an argument, so importing the name would shadow the fixture (ruff F811).
"""

import json
import sys
from datetime import timedelta
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import diagnose as dg  # noqa: E402
import diagnose_ledger as dl  # noqa: E402

pytest_plugins = ["diagnose_fakes"]

from diagnose_fakes import (NOW, FakeRunner, act_alert, good_stdout,  # noqa: E402
                           stamp_at, started_row)


def test_finished_runs_ignores_started_rows():
    rows = [started_row(NOW), {"event": "ok"}, started_row(NOW), {"event": "error"}]
    assert [r["event"] for r in dl.finished_runs(rows)] == ["ok", "error"]


def test_unfinished_started_pairs_per_alert_key_not_by_adjacency():
    """Two runs interleave their rows, so "the next row" is not this run's outcome."""
    rows = [{"event": "started", "alert_key": "a", "ts": stamp_at(NOW - timedelta(minutes=9))},
            {"event": "started", "alert_key": "b", "ts": stamp_at(NOW - timedelta(minutes=8))},
            {"event": "ok", "alert_key": "b", "ts": stamp_at(NOW - timedelta(minutes=7))}]
    assert [r["alert_key"] for r in dl.unfinished_started(rows)] == ["a"]


def test_an_outcome_closes_its_own_start_not_an_abandoned_earlier_one():
    """A retry: an abandoned `started` row, a second start for the same alert, then
    that second run's outcome. Closing the OLDEST pending start cleared the
    abandoned row and left the retry's own start looking unfinished forever."""
    dead = NOW - timedelta(seconds=dl.ABANDON_AFTER_S + 600)
    rows = [started_row(dead, key="a"), started_row(NOW - timedelta(minutes=2), key="a"),
            {"event": "ok", "alert_key": "a", "ts": stamp_at(NOW - timedelta(minutes=1))}]
    assert [r["ts"] for r in dl.unfinished_started(rows)] == [stamp_at(dead)]
    assert dl.in_flight_keys(rows, now=NOW) == set()      # the retry finished
    assert [r["ts"] for r in dl.abandoned_runs(rows, now=NOW)] == [stamp_at(dead)]


def test_an_unfinished_started_row_is_in_flight_while_young_and_abandoned_when_old():
    young = [started_row(NOW - timedelta(seconds=dl.ABANDON_AFTER_S - 60), key="a")]
    old = [started_row(NOW - timedelta(seconds=dl.ABANDON_AFTER_S + 60), key="a")]
    assert dl.in_flight_keys(young, now=NOW) == {"a"} and dl.abandoned_runs(young, now=NOW) == []
    assert dl.in_flight_keys(old, now=NOW) == set() and len(dl.abandoned_runs(old, now=NOW)) == 1


def test_a_finished_run_is_neither_in_flight_nor_abandoned():
    rows = [started_row(NOW - timedelta(days=9), key="a"),
            {"event": "ok", "alert_key": "a", "ts": stamp_at(NOW - timedelta(days=9))}]
    assert dl.in_flight_keys(rows, now=NOW) == set()
    assert dl.abandoned_runs(rows, now=NOW) == []


def test_read_ledger_skips_a_junk_line(box):
    box.ledger.write_text('{"event": "ok"}\nnot json at all\n[1,2]\n{"event": "error"}\n',
                          encoding="utf-8")
    assert [r["event"] for r in dl.read_ledger(box.ledger)] == ["ok", "error"]


def test_a_truncated_row_does_not_swallow_the_reservation_appended_onto_it(box):
    """A crashed write leaves a partial row with no newline; the next `started` row
    lands on the same line. Parsing the line as one object failed and BOTH rows were
    dropped — an unseen reservation, so the daily cap over-spends."""
    box.ledger.write_text('{"ts": "%s", "event": "error"'          # killed mid-write
                          '{"ts": "%s", "event": "started", "alert_key": "k1"}\n'
                          % (stamp_at(NOW), stamp_at(NOW)), encoding="utf-8")
    rows = dl.read_ledger(box.ledger)
    assert [r["event"] for r in rows] == ["started"]
    assert rows[0]["alert_key"] == "k1"
    assert dl.started_today(rows, now=NOW) == 1, "the recovered reservation must count"


def test_appending_never_continues_a_line_that_has_no_newline(box):
    """The other half: a row must not be written ONTO a damaged one, whatever a
    reader can recover afterwards."""
    box.ledger.write_text('{"ts": "%s", "event": "err' % stamp_at(NOW), encoding="utf-8")
    dl.append_ledger({"ts": stamp_at(NOW), "event": "started", "alert_key": "k2"}, box.ledger)
    body = box.ledger.read_text(encoding="utf-8")
    assert body.splitlines()[-1] == json.dumps(
        {"ts": stamp_at(NOW), "event": "started", "alert_key": "k2"})
    assert [r["event"] for r in dl.read_ledger(box.ledger)] == ["started"]


def test_a_brace_inside_a_string_is_not_read_as_a_second_row(box):
    """The known negative for the recovery above: an error message quoting JSON holds
    a `{`, and a row must not be split on it."""
    row = {"ts": stamp_at(NOW), "event": "error", "error": 'reply is not JSON: {"a": 1}'}
    dl.append_ledger(row, box.ledger)
    assert dl.read_ledger(box.ledger) == [row]


# --------------------------------------------------------------------------
# the ledger is a BYTE-oriented record format (review round 2, findings 2 and 3)
# --------------------------------------------------------------------------
#: Every character Python's str.splitlines() treats as a line break but a byte-
#: oriented reader does not. U+2028 is the one the review reproduced; the rest are
#: the same defect wearing a different code point, which is why the fix is the
#: record boundary and not a blocklist of characters.
SPLITLINES_ONLY = (" ", " ", "\x85", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e")


@pytest.mark.parametrize("separator", SPLITLINES_ONLY,
                         ids=[hex(ord(c)) for c in SPLITLINES_ONLY])
def test_a_line_separator_inside_a_value_erases_no_row_and_bypasses_no_cap(box, separator):
    """Finding 2 (HIGH). A value carrying one of these wrote a valid row that the
    reader then discarded — two reservations on disk, zero counted, so the daily cap
    was not enforced and an alert in flight could be reserved twice.

    Asserted through started_today(), not just the row count: the count is the thing
    the cap stands on.
    """
    dl.append_ledger({"ts": stamp_at(NOW), "event": "started", "alert_key": "k1",
                      "plan": "plain"}, box.ledger)
    dl.append_ledger({"ts": stamp_at(NOW), "event": "started", "alert_key": "k2",
                      "plan": "p%sx" % separator}, box.ledger)
    rows = dl.read_ledger(box.ledger)
    assert [r["alert_key"] for r in rows] == ["k1", "k2"]
    assert rows[1]["plan"] == "p%sx" % separator, "the value came back changed"
    assert dl.started_today(rows, now=NOW) == 2, "a reservation nobody counts over-spends the cap"


def test_the_ledger_is_written_as_pure_ascii_one_record_per_newline(box):
    """The writer's half of the same fix: a record cannot CONTAIN a byte that a reader
    might take for a boundary, because every byte written is ASCII. This is what makes
    `split(b"\\n")` a total description of the format rather than a hope."""
    dl.append_ledger({"ts": stamp_at(NOW), "event": "started",
                      "plan": "p x y\x85z é \U0001f600"}, box.ledger)
    blob = box.ledger.read_bytes()
    blob.decode("ascii")                      # raises when a raw separator was written
    assert blob.count(b"\n") == 1 and blob.endswith(b"\n"), "one record, one newline"


def test_a_torn_multibyte_character_costs_one_record_not_the_whole_ledger(box):
    """Finding 3 (MEDIUM). The reader decoded the WHOLE file strictly and caught only
    OSError, so one cut byte — a write killed mid-character — raised
    UnicodeDecodeError and took every intact row with it, permanently: a repair
    newline cannot fix a bad byte. Decoding PER RECORD costs only that record.
    """
    good = json.dumps({"ts": stamp_at(NOW), "event": "started", "alert_key": "k1"}).encode()
    torn = b'{"ts": "x", "event": "started", "alert_key": "\xe2\x80'
    later = json.dumps({"ts": stamp_at(NOW), "event": "ok", "alert_key": "k1"}).encode()
    box.ledger.write_bytes(good + b"\n" + torn + b"\n" + later + b"\n")
    rows = dl.read_ledger(box.ledger)
    assert [r["event"] for r in rows] == ["started", "ok"], "an intact row was lost"
    assert dl.started_today(rows, now=NOW) == 1


def test_a_stored_diagnosis_survives_text_utf8_cannot_encode(box):
    """Finding 4 (MEDIUM) at its source. A reply holding a lone surrogate passed every
    type guard and then raised UnicodeEncodeError inside the STORE — not an OSError,
    so round 2's handler missed it. Escaped on the way out, it cannot raise at all.
    """
    record = {"schema_version": 1, "alert_key": "k", "diagnosed_at": stamp_at(NOW),
              "diagnosis": {"likely_cause": "s15 is \ud800 orphaned"}}
    path = dl.write_diagnosis(record, box.diagnoses)
    path.read_bytes().decode("ascii")
    assert json.loads(path.read_text(encoding="utf-8"))["alert_key"] == "k"

def test_an_unreadable_ledger_is_never_an_empty_ledger(tmp_path, monkeypatch):
    """The daily money cap is counted from this file, so "I cannot read it" must not
    read as "nothing was spent".

    Reproduced before the fix with a full quota of 3 and an injected OSError(EIO):
    _reserve() went from `stop — daily cap 3 reached` to `taken` and wrote a seventh
    row. A missing ledger is still empty — that is a first run, not a failure.
    """
    ledger = tmp_path / "ledger.ndjson"
    assert dl.read_ledger(ledger) == [], "a ledger that does not exist yet is empty"

    ledger.write_bytes(b'{"event": "started", "alert_key": "k"}\n')
    assert len(dl.read_ledger(ledger)) == 1, "the known positive: it reads when readable"

    def _eio(self, *a, **kw):
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(Path, "read_bytes", _eio)
    with pytest.raises(OSError):
        dl.read_ledger(ledger)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))


def test_a_start_at_the_exact_abandon_cutoff_is_in_flight_and_not_abandoned():
    """abandoned_runs (`< cutoff`) and in_flight_keys (`>= cutoff`) split the same
    rows, so they must be exact complements: every unfinished start is one or the
    other, never both and never neither.

    Only a row AT the instant tells them apart, and no test used one. Measured on
    2026-09-21: mutating in_flight_keys to `> cutoff` left all 130 tests green,
    and that row then belonged to neither set — a key no run may reserve, that
    nothing reports as stuck, so the alert is never diagnosed again.
    """
    at_cutoff = NOW - timedelta(seconds=dl.ABANDON_AFTER_S)
    rows = [{"event": "started", "alert_key": "k", "ts": stamp_at(at_cutoff)}]
    assert dl.in_flight_keys(rows, now=NOW) == {"k"}
    assert dl.abandoned_runs(rows, now=NOW) == []
    # The CONTROL: one second older flips cleanly to the other set, so the pair is
    # a boundary rather than a function that always answers "in flight".
    older = [{"event": "started", "alert_key": "k",
              "ts": stamp_at(at_cutoff - timedelta(seconds=1))}]
    assert dl.in_flight_keys(older, now=NOW) == set()
    assert len(dl.abandoned_runs(older, now=NOW)) == 1


# --------------------------------------------------------------------------
# TRUTH-02: no published diagnosis without its ledger row
# --------------------------------------------------------------------------
class OutcomeRowFails(OSError):
    pass


def _fail_the_outcome_append(monkeypatch):
    """Exactly ONE injected failure: the `ok` row. The `started` row and the
    failsafe's `error` row go through the real append."""
    real = dg.append_ledger

    def append(row, *a, **kw):
        if row.get("event") == "ok":
            raise OutcomeRowFails("disk full")
        return real(row, *a, **kw)

    monkeypatch.setattr(dg, "append_ledger", append)


def test_a_failed_outcome_row_unpublishes_the_diagnosis(box, monkeypatch):
    """The file was written, then its `ok` row failed. The ledger said `error`, the
    page showed the diagnosis, and the file's date blocked a new one for 7 days."""
    box.plant_snapshot([act_alert("p1", "2026-09-01T00:00:00+00:00")])
    _fail_the_outcome_append(monkeypatch)
    with pytest.raises(OutcomeRowFails):
        box.run(FakeRunner(good_stdout()))
    rows = box.rows()
    assert [r["event"] for r in rows] == ["started", "error"]
    assert "OutcomeRowFails" in rows[-1]["error"]
    assert list(box.diagnoses.glob("*.json")) == [], "a diagnosis with no ledger row"
    assert dg.too_recent(rows[0]["alert_key"], NOW) is None, "the alert stays blocked"


def test_an_undo_that_fails_hides_neither_the_error_nor_the_failsafe_row(box, monkeypatch):
    """The accepted limit: when the undo cannot delete the file, the file stays, but
    the ORIGINAL exception still reaches _attempt() and its `error` row is written."""
    box.plant_snapshot([act_alert("p1", "2026-09-01T00:00:00+00:00")])
    _fail_the_outcome_append(monkeypatch)

    def no_unlink(self, *a, **kw):
        raise PermissionError("read-only store")

    monkeypatch.setattr(Path, "unlink", no_unlink)
    with pytest.raises(OutcomeRowFails):
        box.run(FakeRunner(good_stdout()))
    rows = box.rows()
    assert [r["event"] for r in rows] == ["started", "error"]
    assert "OutcomeRowFails" in rows[-1]["error"], "the undo's error replaced the real one"
    assert len(list(box.diagnoses.glob("*.json"))) == 1, "the known limit: the file stays"
