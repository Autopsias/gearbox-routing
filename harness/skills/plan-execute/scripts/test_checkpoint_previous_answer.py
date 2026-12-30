import json

import checkpoint_answer as ca
import findings_digest as fd


def test_checkpoint_shows_the_owners_earlier_words(tmp_path):
    action = {"action": "checkpoint", "checkpoint_session": "s10"}

    def call():
        return ca.handle(tmp_path, {}, {}, action, False, None, None)

    assert call() == {}
    rows = [{"at": "2026-01-01T01:00:00+00:00", "session": "s10", "answers_checkpoint": "c1", "answer": "old"},
            {"at": "2026-01-01T02:00:00+00:00", "session": "s10", "answers_checkpoint": "c2", "answer": "yes"},
            {"at": "2026-01-01T03:00:00+00:00", "session": "s10", "id": "h1", "answer": "a halt answer"},
            {"at": "2026-01-01T04:00:00+00:00", "session": "s11", "answers_checkpoint": "c3", "answer": "other"}]
    (tmp_path / fd.ANSWERS_FILE).write_text("".join(json.dumps(r) + "\n" for r in rows))
    assert call() == {"previous_answer": {"at": "2026-01-01T02:00:00+00:00", "answer": "yes"}}
    log = tmp_path / "_changelog.ndjson"
    later = "2099-01-01T00:00:00+00:00"
    (tmp_path / fd.ANSWERS_FILE).write_text(json.dumps({"at": "2026-01-01T00:00:00+00:00", "session": "s10",
                                                        "answers_checkpoint": "c", "answer": "yes"}) + "\n")
    log.write_text(json.dumps({"op": "redispatch", "session": "s10", "at": later}) + "\n")
    assert call()["previous_answer"]["answer"] == "yes"
    log.write_text(json.dumps({"op": "amend-session", "session": "s10", "at": later}) + "\n")
    assert call() == {}
    log.write_text("")
    with (tmp_path / fd.ANSWERS_FILE).open("a") as f:
        f.write(json.dumps({"at": "2026-01-02T00:00:00+00:00", "session": "s10",
                            "answers_checkpoint": "c2", "given": False, "answer": None}) + "\n")
    assert call() == {}
