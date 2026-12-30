"""A reply that is a file path is an answer. A slash command is not."""
import pytest
import questions

PATHS = ("/Users/me/Downloads/report.pdf", "/tmp/a.txt is the file")
NOT_ANSWERS = ("/compact", "/model sonnet", "/codex:rescue look at it", "<command-name>x</command-name>", "[Request interrupted]", "continue")


@pytest.mark.planted("scripts/run_board/questions.py", r"|/[\w:-]+(?:\s.*)?|", r"|/.*|")
def test_only_a_path_is_an_answer():
    assert [t for t in (*PATHS, *NOT_ANSWERS) if not questions.GO_ON.fullmatch(t)] == list(PATHS)
