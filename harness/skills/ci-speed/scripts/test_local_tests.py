"""local_tests.py: which commands count as a test run, and how long each one took."""
import json

import local_tests as lt
import pytest


@pytest.mark.parametrize("command,counts", [
    ("cd x && scripts/pytest-m -q skills/council", True), ("$P -B -m pytest -q tests/a.py | tail -3", True), ("make check", True),
    ("npm run test:unit", True), ("git grep -n pytest", False), ("ps -axo command | grep pytest", False), ("cat pytest.ini", False),
    ("python3 - <<'E'\nrun('pytest -q')\nE", False)])
def test_only_a_started_runner_counts(command, counts):
    assert lt.is_test(command) is counts


def _line(minute, content, cwd="/Users/u/code/example-project"):
    return json.dumps({"timestamp": f"2026-12-01T10:{minute:02}:00Z", "cwd": cwd, "message": {"content": content}})


def test_a_background_run_lasts_until_its_end_notice(tmp_path):
    use = lambda i, c: [{"type": "tool_use", "name": "Bash", "id": i, "input": {"command": c}}]  # noqa: E731
    got = lambda i, t: [{"type": "tool_result", "tool_use_id": i, "content": t}]  # noqa: E731
    f = tmp_path / "s.jsonl"
    f.write_text("\n".join([_line(0, use("a", "pytest -q")), _line(2, got("a", "3 passed")), _line(3, use("b", "make test")),
                            _line(3, got("b", "Command running in background with ID: x")), "not json",
                            _line(13, "<tool-use-id>b</tool-use-id> govrun: overflow to AWS (u)"), _line(14, use("c", "ls"))]))
    assert lt.runs_in(str(f)) == [("example-project", 120.0, False), ("example-project", 600.0, True)]
