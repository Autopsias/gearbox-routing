"""Tests for project note search (notes.py) and historical measurement (note_cases.py).

Fixed timestamps and invented plain-English texts only. No test starts real claude or orca,
and no test reads or writes outside tmp_path.
"""
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import note_cases  # noqa: E402
import notes  # noqa: E402

NOW = 1_798_600_000.0  # 2026-12-30 03:06:40 UTC fixed timestamp
PRIVATE_DIRS = (
    "-Users-alice-CoworkWorkspaces-your-vault",
    "-Users-alice-DeveloperFolder-your-vault",
    "-Users-alice-Downloads-your-vault",
    "-Users-alice-DeveloperFolder-example_app",
    "-Users-alice-DeveloperFolder-example-notes",
    "-Users-alice-DeveloperFolder-example-service",
    "-Users-alice-DeveloperFolder-example-transcripts",
    "-Users-alice-DeveloperFolder-your-vault-cos",
    "-Users-alice-DeveloperFolder-brand-new-project",
    "-Users-alice-your-workspace-your-private-harness",
    "your-workspace",
    "example_app",
    "example-notes",
    "example-service",
    "example-transcripts",
    "unknown-future-repo",
)


def _write_note(home: Path, proj_dir: str, filename: str, content: str, mtime: float) -> Path:
    mem = home / ".claude" / "projects" / proj_dir / "memory"
    mem.mkdir(parents=True, exist_ok=True)
    path = mem / filename
    path.write_text(content, encoding="utf-8")
    os.utime(path, (mtime, mtime))
    return path


def _note_md(name: str, desc: str, body: str) -> str:
    return "---\nname: %s\ndescription: %s\ntype: feedback\n---\n\n%s\n" % (name, desc, body)


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00", "Z")


@pytest.fixture(autouse=True)
def _reset_cache():
    notes.clear_cache()
    yield
    notes.clear_cache()


@pytest.mark.planted("scripts/run_board/notes.py", "if not ON:\n        return []", "if ON:\n        return []")
def test_switch_off_returns_empty_and_switch_on_returns_rows(tmp_path, monkeypatch):
    _write_note(
        tmp_path,
        "-Users-alice-your-private-harness",
        "worktree_lock.md",
        _note_md("Worktree lock", "Give git worktree add enough time.", "Killing git worktree add early leaves index lock files."),
        NOW - 3600,
    )
    events = [{"tab": "your-private-harness", "words": "git worktree add failed with index lock"}]
    assert notes.ON is False
    assert notes.find(events, now=NOW, home=tmp_path) == []
    monkeypatch.setattr(notes, "ON", True)
    rows = notes.find(events, now=NOW, home=tmp_path)
    assert len(rows) == 1
    assert "[your-private-harness]" in rows[0] and "worktree_lock" in rows[0]
    assert "2026-12-30" in rows[0] and "Give git worktree add enough time." in rows[0]
    assert len(rows[0]) <= notes.MAX_CHARS


@pytest.mark.parametrize("proj_dir", PRIVATE_DIRS)
def test_private_and_unknown_projects_never_show_for_any_tab(tmp_path, monkeypatch, proj_dir):
    token = "zebrafish_quartz_windmill_77"
    _write_note(
        tmp_path,
        proj_dir,
        "sensitive_lesson.md",
        _note_md("Sensitive lesson", "Private rule about %s." % token, "Always apply %s in private workflows." % token),
        NOW - 1800,
    )
    _write_note(
        tmp_path,
        "-Users-alice-your-private-harness",
        "public_lesson.md",
        _note_md("Public lesson", "Ordinary build check.", "Run pytest before pushing changes."),
        NOW - 1800,
    )
    monkeypatch.setattr(notes, "ON", True)
    for tab in (proj_dir, "your-private-harness", "example-project", "unknown-tab"):
        rows = notes.find([{"tab": tab, "words": "How should we handle %s right now?" % token}], now=NOW, home=tmp_path)
        assert rows == []
        assert notes.allowed_project(proj_dir) is None


def test_younger_notes_excluded_for_past_replay(tmp_path, monkeypatch):
    _write_note(
        tmp_path,
        "-Users-alice-DeveloperFolder-example-project",
        "old_note.md",
        _note_md("Old note", "Graph cache warmup rule.", "Warm the graph cache before starting queries."),
        NOW - 600,
    )
    _write_note(
        tmp_path,
        "-Users-alice-DeveloperFolder-example-project",
        "future_note.md",
        _note_md("Future note", "Graph cache invalidation rule.", "Invalidate graph cache on schema migration."),
        NOW + 120,
    )
    monkeypatch.setattr(notes, "ON", True)
    rows = notes.find([{"tab": "example-project", "words": "graph cache invalidation schema migration"}], now=NOW, home=tmp_path)
    assert len(rows) == 1
    assert "old_note" in rows[0] and "future_note" not in rows[0]


def test_round_robin_caps_at_five_rows_and_deduplicates_exact_copies(tmp_path, monkeypatch):
    shared_text = _note_md("Shared build", "Always run ruff first.", "Run ruff check on staged Python files before commit.")
    _write_note(tmp_path, "-Users-alice-your-private-harness", "shared_build.md", shared_text, NOW - 5000)
    _write_note(tmp_path, "-Users-alice-DeveloperFolder-Gearbox", "shared_build.md", shared_text, NOW - 4000)
    for i in range(1, 5):
        _write_note(
            tmp_path, "-Users-alice-your-private-harness", "gear_%d.md" % i,
            _note_md("Gear %d" % i, "Lint step %d." % i, "Ruff lint check number %d for Python files." % i),
            NOW - 3000 + i * 10,
        )
        _write_note(
            tmp_path, "-Users-alice-DeveloperFolder-example-project", "mem_%d.md" % i,
            _note_md("Mem %d" % i, "Graph index %d." % i, "Graph vector index repair number %d." % i),
            NOW - 3000 + i * 10,
        )
        _write_note(
            tmp_path, "-Users-alice-DeveloperFolder-example-bot", "trd_%d.md" % i,
            _note_md("Trd %d" % i, "Order feed %d." % i, "Market order feed timeout number %d." % i),
            NOW - 3000 + i * 10,
        )
    monkeypatch.setattr(notes, "ON", True)
    events = [
        {"tab": "your-private-harness", "words": "ruff check staged python lint"},
        {"tab": "example-project", "words": "graph vector index repair"},
        {"tab": "example-bot", "words": "market order feed timeout"},
    ]
    rows = notes.find(events, now=NOW, home=tmp_path)
    assert len(rows) == 5
    # Exact copy appears at most once; round-robin includes all three projects in first 3 rows
    assert sum("shared_build" in r for r in rows) <= 1
    first_three = " ".join(rows[:3])
    assert "[your-private-harness]" in first_three and "[example-project]" in first_three and "[example-bot]" in first_three
    assert rows and all(len(r) <= notes.MAX_CHARS and "\n" not in r for r in rows)


def test_long_description_and_sentence_stay_within_400_chars(tmp_path, monkeypatch):
    long_desc = "Detailed rule about database backups " * 15
    long_body = "First generic line.\n" + ("Important checkpoint recovery sentence for database backups " * 15) + "."
    _write_note(tmp_path, "-Users-alice-your-private-harness", "backup_rule.md", _note_md("Backup", long_desc, long_body), NOW - 1000)
    monkeypatch.setattr(notes, "ON", True)
    rows = notes.find([{"tab": "your-private-harness", "words": "checkpoint recovery database backups"}], now=NOW, home=tmp_path)
    assert len(rows) == 1
    assert len(rows[0]) <= 400
    assert rows[0].startswith("- [your-private-harness] backup_rule (" + "2026-12-30" + "): ")
    assert "checkpoint recovery" in rows[0]


def test_cache_skips_reread_until_file_changes(tmp_path, monkeypatch):
    note_path = _write_note(
        tmp_path, "-Users-alice-your-private-harness", "cache_rule.md",
        _note_md("Cache rule", "Keep parser cache warm.", "Avoid reading unchanged markdown notes on each tick."),
        NOW - 2000,
    )
    reads = []
    real_read_text = Path.read_text

    def counted_read(self, *args, **kwargs):
        if self.suffix == ".md":
            reads.append(self.name)
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", counted_read)
    monkeypatch.setattr(notes, "ON", True)
    events = [{"tab": "your-private-harness", "words": "parser cache unchanged markdown notes"}]
    first = notes.find(events, now=NOW, home=tmp_path)
    assert len(first) == 1 and len(reads) == 1
    second = notes.find(events, now=NOW, home=tmp_path)
    assert second == first and len(reads) == 1  # zero extra reads when nothing changed
    updated = _note_md("Cache rule", "Refresh parser cache on change.", "Reload markdown notes only when mtime changes.")
    note_path.write_text(updated, encoding="utf-8")
    os.utime(note_path, (NOW - 100, NOW - 100))
    third = notes.find(events, now=NOW, home=tmp_path)
    assert len(reads) == 2 and "Refresh parser cache on change." in third[0]


def test_note_cases_collects_splits_counts_losses_and_omits_private_text(tmp_path):
    # Create 4 allowed notes + 1 private note, with transcripts opening them at fixed timestamps
    proj_ok = "-Users-alice-your-private-harness"
    proj_priv = "-Users-alice-DeveloperFolder-example-notes"
    secret_phrase = "unique_private_phrase_never_printed"
    tab_phrase = "unique_tab_utterance_never_printed"
    topics = ("alpha", "bravo", "charlie", "delta")
    for i, topic in enumerate(topics):
        _write_note(
            tmp_path, proj_ok, "lesson_%s.md" % topic,
            _note_md("Lesson %s" % topic, "Fix pipeline %s stage." % topic, "Always check build %s stage and %s." % (topic, secret_phrase)),
            NOW - 10_000 + i * 10,
        )
    _write_note(
        tmp_path, proj_priv, "private_note.md",
        _note_md("Private", "Secret medical journal.", "Contains %s details." % secret_phrase),
        NOW - 10_000,
    )
    # Also write a note modified AFTER the case (must not count)
    _write_note(
        tmp_path, proj_ok, "too_new.md",
        _note_md("Too new", "Future rule.", "Written after the case."),
        NOW - 10,
    )
    # Build one transcript per case
    tdir = tmp_path / ".claude" / "projects" / proj_ok
    tdir.mkdir(parents=True, exist_ok=True)
    for i, topic in enumerate(topics):
        ts = NOW - 4000 + i * 600
        recs = [
            {"type": "user", "origin": {"kind": "human"}, "timestamp": _iso(ts - 20), "message": {"content": "%s build %s stage" % (tab_phrase, topic)}},
            {
                "type": "assistant", "timestamp": _iso(ts),
                "message": {"content": [
                    {"type": "text", "text": "Checking build %s stage pipeline failure now." % topic},
                    {"type": "tool_use", "name": "Read", "input": {"file_path": "/Users/alice/.claude/projects/%s/memory/lesson_%s.md" % (proj_ok, topic)}},
                    {"type": "tool_use", "name": "Read", "input": {"file_path": "/Users/alice/.claude/projects/%s/memory/too_new.md" % proj_ok}},
                ]},
            },
        ]
        tp = tdir / ("sess_%d.jsonl" % i)
        tp.write_text("\n".join(json.dumps(r) for r in recs) + "\n", encoding="utf-8")
        os.utime(tp, (ts, ts))
    # Private transcript case
    ts_p = NOW - 1500
    recs_p = [
        {"type": "user", "origin": {"kind": "human"}, "timestamp": _iso(ts_p - 20), "message": {"content": "Check my private journal notes please."}},
        {
            "type": "assistant", "timestamp": _iso(ts_p),
            "message": {"content": [
                {"type": "text", "text": "Reading the private journal note right now."},
                {"type": "tool_use", "name": "Read", "input": {"file_path": "/Users/alice/.claude/projects/%s/memory/private_note.md" % proj_priv}},
            ]},
        },
    ]
    tp_p = tdir / "sess_priv.jsonl"
    tp_p.write_text("\n".join(json.dumps(r) for r in recs_p) + "\n", encoding="utf-8")
    os.utime(tp_p, (ts_p, ts_p))

    data = note_cases.collect_cases(days=7.0, home=tmp_path, now=NOW)
    assert isinstance(data, dict)
    assert data["total_valid"] == 5
    assert data["lost_total"] == 1 and data["lost"] == {proj_priv: 1}
    assert len(data["older"]) == 2 and len(data["newer"]) == 2

    word_row = note_cases.eval_words(data["corpus"], data["newer"])
    assert word_row["n"] == 2 and word_row["hit_1ev"] == 2 and word_row["hit_3ev"] == 2
    model_row = note_cases.eval_small_model(
        data["corpus"], data["newer"], max_usd=1.0, workers=1,
        ask=lambda _prompt: ([0], 0.5, 0.001, ""),
    )
    assert model_row["n"] == 2 and model_row["hit_1ev"] == 2 and model_row["errors"] == 0
    table = note_cases.format_table(data, [word_row, model_row], split_name="newer")
    assert secret_phrase not in table and tab_phrase not in table
    assert "Lost to allowlist: 1" in table and "Switch: ON = True" in table


def test_passes_bar_checks_all_three_limits():
    assert note_cases.passes_bar({"n": 40, "hit_3ev": 20, "run_s": 9.9, "run_usd": 0.019}) is True
    assert note_cases.passes_bar({"n": 40, "hit_3ev": 19, "run_s": 1.0, "run_usd": 0.0}) is False
    assert note_cases.passes_bar({"n": 40, "hit_3ev": 30, "run_s": 10.0, "run_usd": 0.0}) is False
    assert note_cases.passes_bar({"n": 40, "hit_3ev": 30, "run_s": 1.0, "run_usd": 0.02}) is False


def test_symlinks_to_private_projects_are_ignored(tmp_path):
    priv = _write_note(
        tmp_path, "-Users-alice-DeveloperFolder-example-notes", "secret.md",
        _note_md("Secret", "Hidden note.", "unique_symlink_leak_token"),
        NOW - 100,
    )
    ok_mem = tmp_path / ".claude" / "projects" / "-Users-alice-your-private-harness" / "memory"
    ok_mem.mkdir(parents=True, exist_ok=True)
    (ok_mem / "linked.md").symlink_to(priv)
    note_stats, idx_stats = notes._scan_allowed(tmp_path)
    assert note_stats == [] and idx_stats == []
    # Symlinked project directory is also skipped
    (tmp_path / ".claude" / "projects" / "-Users-alice-your-private-harness-link").symlink_to(priv.parent.parent)
    note_stats, idx_stats = notes._scan_allowed(tmp_path)
    assert note_stats == [] and idx_stats == []
