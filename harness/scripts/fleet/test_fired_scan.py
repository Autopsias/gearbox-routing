"""_fired_from_transcripts's per-file cache (cost-01): a scan that already has
a correct cache entry for a file must not read that file again, a changed
file must be re-read, and a corrupt or missing cache must fall back to a full
rescan rather than crash or return nothing. Nothing here touches the real
~/.gearbox-state/fleet cache.
"""

import json
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import collect_left_behind as cl  # noqa: E402


def _write_transcript(path, commands):
    path.write_text("\n".join(
        json.dumps({"type": "user",
                    "message": {"content": f"<command-name>/{name}</command-name>"}})
        for name in commands) + "\n")


def _claude_dir_with(tmp_path, commands):
    claude_dir = tmp_path / "claude"
    proj = claude_dir / "projects" / "proj1"
    proj.mkdir(parents=True)
    fp = proj / "session.jsonl"
    _write_transcript(fp, commands)
    return claude_dir, fp


def test_unchanged_cached_file_is_not_reopened(tmp_path, monkeypatch):
    claude_dir, fp = _claude_dir_with(tmp_path, ["plan-execute"])
    cache_path = tmp_path / "cache.json"

    # First run builds the cache.
    names = cl._fired_from_transcripts(claude_dir, cache_path)
    assert names == {"plan-execute"}

    # Second run: the file's size/mtime match the cache entry exactly, so
    # _fired_in_file must never be called for it. Make it raise if it is.
    def _boom(_fp):
        raise AssertionError("cached file was reopened despite an unchanged size/mtime")

    monkeypatch.setattr(cl, "_fired_in_file", _boom)
    names = cl._fired_from_transcripts(claude_dir, cache_path)
    assert names == {"plan-execute"}


def test_changed_file_is_re_read(tmp_path):
    claude_dir, fp = _claude_dir_with(tmp_path, ["plan-execute"])
    cache_path = tmp_path / "cache.json"

    names = cl._fired_from_transcripts(claude_dir, cache_path)
    assert names == {"plan-execute"}

    # Rewrite with different content (and therefore a different size/mtime):
    # the cache entry no longer matches, so the new command must show up.
    _write_transcript(fp, ["plan-execute", "routing-retro"])
    names = cl._fired_from_transcripts(claude_dir, cache_path)
    assert names == {"plan-execute", "routing-retro"}


def test_corrupt_cache_gives_the_same_result_as_no_cache(tmp_path):
    claude_dir, fp = _claude_dir_with(tmp_path, ["plan-execute", "routing-retro"])

    no_cache = cl._fired_from_transcripts(claude_dir, tmp_path / "missing-cache.json")

    corrupt_cache_path = tmp_path / "corrupt-cache.json"
    corrupt_cache_path.write_text("{not valid json")
    with_corrupt_cache = cl._fired_from_transcripts(claude_dir, corrupt_cache_path)

    assert with_corrupt_cache == no_cache == {"plan-execute", "routing-retro"}
    # And the corrupt cache is replaced by a valid one, not left broken.
    assert json.loads(corrupt_cache_path.read_text())


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
