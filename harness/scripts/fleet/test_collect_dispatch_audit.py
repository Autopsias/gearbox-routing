"""dispatch_audit_left_behind (moved here from test_collect_alerts.py, truth-03):
collect_alerts.py is pinned at its 500-line limit, and this collector now lives
in collect_left_behind.py. Nothing here touches the real ~/.gearbox-state.

truth-03: an unreadable marker (missing file content, non-object JSON, a
missing or unparsable `stamped_at`) must return ONE visible row naming the
marker file, never an empty list that looks like "nothing to do".
"""

import json
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import collect_left_behind as cl  # noqa: E402


def test_dispatch_audit_left_behind_counts_rows_after_the_marker(tmp_path, monkeypatch):
    marker = tmp_path / ".last-aggregated"
    marker.write_text(json.dumps({"stamped_at": "2026-09-01T00:00:00+00:00"}))
    ledger = tmp_path / "dispatch-audit.ndjson"
    ledger.write_text(
        json.dumps({"ts": "2026-08-01T00:00:00Z"}) + "\n"
        + json.dumps({"ts": "2026-09-05T00:00:00Z"}) + "\n"
        + json.dumps({"ts": "2026-09-06T00:00:00Z"}) + "\n")
    monkeypatch.setattr(cl, "LAST_AGGREGATED", marker)
    monkeypatch.setattr(cl, "DISPATCH_AUDIT", ledger)
    out = cl.dispatch_audit_left_behind(cl.datetime.now(cl.timezone.utc))
    assert len(out) == 1
    assert out[0]["count"] == 2


def test_dispatch_audit_left_behind_no_marker_is_empty(tmp_path, monkeypatch):
    monkeypatch.setattr(cl, "LAST_AGGREGATED", tmp_path / "nope.json")
    monkeypatch.setattr(cl, "DISPATCH_AUDIT", tmp_path / "nope.ndjson")
    assert cl.dispatch_audit_left_behind(cl.datetime.now(cl.timezone.utc)) == []


def test_dispatch_audit_left_behind_unreadable_marker_is_one_visible_row(tmp_path, monkeypatch):
    # A malformed stamped_at must not silence the row (truth-03): it must
    # return exactly one row that names the marker file and says "unreadable",
    # not the [] that used to look identical to "nothing to do".
    marker = tmp_path / ".last-aggregated"
    marker.write_text(json.dumps({"stamped_at": "not-a-timestamp"}))
    ledger = tmp_path / "dispatch-audit.ndjson"
    ledger.write_text(json.dumps({"ts": "2026-09-06T00:00:00Z"}) + "\n")
    monkeypatch.setattr(cl, "LAST_AGGREGATED", marker)
    monkeypatch.setattr(cl, "DISPATCH_AUDIT", ledger)
    out = cl.dispatch_audit_left_behind(cl.datetime.now(cl.timezone.utc))
    assert len(out) == 1
    assert str(marker) in out[0]["text"]
    assert "unreadable" in out[0]["text"]
    assert out[0]["fix_command"] == "/routing-retro"

    # A good marker, then one naive-timestamp row (no tzinfo) and one after
    # it: the naive row must be normalised, not raise, and still be counted.
    marker.write_text(json.dumps({"stamped_at": "2026-09-01T00:00:00+00:00"}))
    ledger.write_text(
        json.dumps({"ts": "2026-09-05T00:00:00"}) + "\n"  # naive, after marker
        + json.dumps({"ts": "not-a-timestamp"}) + "\n"    # malformed row, skipped
        + json.dumps({"ts": "2026-09-06T00:00:00Z"}) + "\n")
    out = cl.dispatch_audit_left_behind(cl.datetime.now(cl.timezone.utc))
    assert len(out) == 1
    assert out[0]["count"] == 2


def test_dispatch_audit_left_behind_json_rows_that_are_not_objects_are_skipped_not_crashes(
        tmp_path, monkeypatch):
    # `null`, a list and a bare number all parse fine and then have no .get().
    # A non-object marker is the same "unreadable" row as any other bad
    # marker; a non-object LEDGER row must be skipped, not crash the whole
    # collector.
    marker, ledger = tmp_path / ".last-aggregated", tmp_path / "dispatch-audit.ndjson"
    monkeypatch.setattr(cl, "LAST_AGGREGATED", marker)
    monkeypatch.setattr(cl, "DISPATCH_AUDIT", ledger)
    marker.write_text("null")
    ledger.write_text(json.dumps({"ts": "2026-09-05T00:00:00Z"}) + "\n")
    out = cl.dispatch_audit_left_behind(cl.datetime.now(cl.timezone.utc))
    assert len(out) == 1 and "unreadable" in out[0]["text"]

    marker.write_text(json.dumps({"stamped_at": "2026-09-01T00:00:00+00:00"}))
    ledger.write_text("null\n[1, 2]\n12\n" + json.dumps({"ts": "2026-09-05T00:00:00Z"}) + "\n")
    out = cl.dispatch_audit_left_behind(cl.datetime.now(cl.timezone.utc))
    assert len(out) == 1 and out[0]["count"] == 1


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
