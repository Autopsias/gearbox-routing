"""The turn of each document and of each repo: from the record, without network."""
import json
import shlex

import keep
import keep_log
import keep_look
import keep_repos
import keep_rotation
import pytest

A, B = "a" * 40, "b" * 40
MD = "skills/repo-health/references/keep.md"
REVIEWS = "skills/repo-health/references/reviews.md"


def entry(name, docs):
    return {"name": name, "path": f"/nowhere/{name}", "github": f"{keep_repos.account()}/{name}",
            "default_branch": "main", "docs": docs}


LISTING = {"repos": [entry("one", ["README.md", "rules"]), entry("two", ["README.md"])]}


class Fake:
    def __init__(self):
        self.head: dict[str, str | None] = {"one": A, "two": A}
        self.files = {"one": ["README.md", "rules/a.md", "rules/b.md", "rules/x.py"], "two": ["README.md"]}
        self.cut = False

    def get(self, path):
        repo = path.split("/")[2]
        if self.head[repo] is None:
            raise keep_look.ReadError("HTTP 404")
        if "/git/trees/" in path:
            return {"truncated": self.cut,
                    "tree": [{"path": p, "mode": "100644"} for p in self.files[repo]]}
        return {"sha": self.head[repo]}


@pytest.fixture
def token(monkeypatch, tmp_path):
    monkeypatch.setattr(keep_log, "DIR", tmp_path)
    monkeypatch.setattr(keep_repos, "load", lambda: LISTING)
    return keep_log.start()["token"]


def due(fake):
    return [(repo, path) for repo, path, _ in keep_rotation.documents(LISTING, fake)[0]]


def test_every_document_gets_its_turn(token, monkeypatch):
    monkeypatch.setattr(keep_rotation, "PER_RUN", 2)
    fake, seen = Fake(), []
    for week in range(4):
        fake.head.update(dict.fromkeys(("one", "two"), str(week) * 40))   # each repo moved on
        found = keep_rotation.documents(LISTING, fake)[0][:2]
        keep_rotation.show_documents(LISTING, fake, token)
        for repo, path, head in found:
            keep_rotation.mark_read(token, repo, path, head)
            seen.append((repo, path))
    every = [("one", "README.md"), ("one", "rules/a.md"), ("one", "rules/b.md"), ("two", "README.md")]
    assert seen[:4] == every                    # equal age: list order, then path; all before any repeat
    assert seen[4:] == every


def test_a_chosen_document_stays_due_and_a_read_one_waits_for_a_new_commit(token):
    fake = Fake()
    assert due(fake) == due(fake) and len(due(fake)) == 4
    keep_rotation.mark_read(token, "two", "README.md", A)
    assert ("two", "README.md") not in due(fake)
    fake.head["two"] = B                        # also what a force-push looks like
    assert ("two", "README.md") in due(fake)


def test_a_deleted_document_an_unread_repo_and_a_cut_tree_are_reported(token):
    fake = Fake()
    fake.files["two"] = ["NEW.md"]
    assert keep_rotation.documents(LISTING, fake)[1] == ["two: README.md: no such document on aaaaaaaa"]
    fake.head["two"] = None
    found, unread, _ = keep_rotation.documents(LISTING, fake)
    assert len(found) == 3 and unread == ["two: HTTP 404"]
    fake.cut = True
    assert keep_rotation.documents(LISTING, fake)[0] == []


def test_an_unreadable_record_is_never_nothing_due(token, capsys):
    (keep_log.DIR / "log.ndjson").write_text("not a row\n")
    for command in ("docs", "faults"):
        assert keep.main([command]) == 1
        out = capsys.readouterr()
        assert "cannot be read" in out.err and "due" not in out.out


def test_without_a_token_the_repo_turn_stays(token):
    fake = Fake()
    assert keep_rotation.turn(LISTING, fake)[0] == keep_rotation.turn(LISTING, fake)[0] == "one"
    keep_rotation.mark_searched(token, "one")
    assert keep_rotation.turn(LISTING, fake)[0] == "two"
    keep_rotation.mark_searched(token, "two")
    assert keep_rotation.turn(LISTING, fake)[0] == "one"
    fake.head["one"] = None                     # it cannot be read: the next one runs, it keeps its turn
    assert keep_rotation.turn(LISTING, fake) == ("two", A, ["one: HTTP 404"])
    fake.head["one"] = A
    assert keep_rotation.turn(LISTING, fake)[0] == "one"


def test_the_commands_write_one_row_only_for_a_listed_document_and_the_token(token, capsys):
    assert keep.main(["docs-read", "two", "README.md", A, "--token", "wrong"]) == 1
    assert keep.main(["docs-read", "two", "other.md", A, "--token", token]) == 1
    assert keep.main(["docs-read", "two", "README.md", "abc", "--token", token]) == 1
    assert keep.main(["faults-done", "nobody", "--token", token]) == 1
    assert keep.main(["docs-read", "two", "README.md", A, "--token", token]) == 0
    assert keep.main(["faults-done", "two", "--token", token]) == 0
    rows = [json.loads(line) for line in (keep_log.DIR / "log.ndjson").read_text().split("\n") if line]
    assert [r["kind"] for r in rows] == ["run_start", "doc_read", "faults_searched"]


def test_a_repo_without_github_is_read_in_its_checkout(token):
    calls = []

    class Git:
        def call(self, argv):
            calls.append(argv[3])
            return A + "\n" if argv[3] == "rev-parse" else "100644 blob x\tREADME.md\x00120000 blob y\tAGENTS.md\x00"

    local = {**entry("three", ["README.md"]), "github": None}
    assert keep_rotation.documents({"repos": [local]}, Git())[:2] == ([("three", "README.md", A)], [])
    assert calls == ["rev-parse", "ls-tree"]


@pytest.mark.planted(MD, "Never for one that was not read whole.", "Also for one that was skipped.")
def test_the_text_marks_only_a_read_document():
    assert "Never for one that was not read whole." in keep.JOB.read_text(encoding="utf-8")


@pytest.mark.planted(REVIEWS, "[keep.md § Old faults](keep.md#old-faults)", "the usual search")
def test_the_trust_ladder_points_at_the_old_fault_steps():
    reviews = keep.JOB.parent.joinpath("reviews.md").read_text(encoding="utf-8")
    assert "[keep.md § Old faults](keep.md#old-faults)" in reviews


def test_with_new_documents_in_every_run_each_document_gets_its_turn(token, monkeypatch, capsys):
    monkeypatch.setattr(keep_rotation, "PER_RUN", 2)
    fake, seen = Fake(), []
    for week in range(9):
        fake.head.update(dict.fromkeys(("one", "two"), f"{week:040x}"))
        fake.files["one"].append(f"rules/0new{week}.md")       # sorts before the old ones
        keep_rotation.show_documents(LISTING, fake, token)
        for line in capsys.readouterr().out.split("\n")[:2]:
            repo, path, head = shlex.split(line)
            keep_rotation.mark_read(token, repo, path, head)
            seen.append((repo, path))
    # 5 documents at the first run: all within ceil(5 / 2) = 3 runs
    first = {("one", "README.md"), ("one", "rules/0new0.md"), ("one", "rules/a.md"), ("one", "rules/b.md"),
             ("two", "README.md")}
    assert first <= set(seen[:6])
    assert {("one", f"rules/0new{week}.md") for week in range(5)} <= set(seen)


def test_a_document_that_is_never_read_does_not_block_the_others(token, monkeypatch, capsys):
    monkeypatch.setattr(keep_rotation, "PER_RUN", 2)
    fake, listed = Fake(), []
    for _ in range(2):                                          # nothing is ever marked read
        keep_rotation.show_documents(LISTING, fake, token)
        listed += capsys.readouterr().out.split("\n")[:2]
    assert len(set(listed)) == 4


def test_a_search_that_never_ends_does_not_block_the_other_repos(token, capsys):
    named = []
    for _ in range(4):                                          # faults-done never runs
        assert keep_rotation.show_faults(LISTING, Fake(), token) == 0
        named.append(capsys.readouterr().out.split()[0])
    assert named == ["one", "two", "one", "two"]


def test_a_printed_path_is_whole_and_a_control_character_is_refused(token, capsys):
    long = "rules/" + "deep/" * 60 + "a file.md"
    fake = Fake()
    fake.files["one"] = [long, "rules/bad\nname.md"]
    fake.files["two"] = []
    keep_rotation.show_documents(LISTING, fake, token)
    out = capsys.readouterr().out
    assert shlex.split(out.split("\n")[0]) == ["one", long, A]
    assert "not checked: one: 'rules/bad\\nname.md': a control character" in out


def test_a_restricted_run_searches_only_its_repos(token, monkeypatch, capsys):
    monkeypatch.setattr(keep_look, "Reader", Fake)
    assert keep.main(["faults", "--repos", "two", "--token", token]) == 0
    assert capsys.readouterr().out.split()[0] == "two"
    assert keep.main(["docs", "--repos", "two", "--token", token]) == 0
    assert capsys.readouterr().out.split()[0] == "two"
    for command in ("docs", "faults"):
        assert keep.main([command, "--repos", "nobody"]) == 1
        assert "not in keep-repos.json: nobody" in capsys.readouterr().err


def test_the_prompt_of_a_restricted_run_names_the_option(token):
    listing = {**LISTING, "excluded": [], "repos": [{**e, "mode": "merge", "one_test": None} for e in LISTING["repos"]]}
    text = keep.prompt_text(listing, "two", False)
    assert "keep.py docs --repos two --token <token>" in text
    assert "keep.py faults --repos two --token <token>" in text


def test_the_commands_of_the_text_take_the_token(token, monkeypatch):
    monkeypatch.setattr(keep_look, "Reader", Fake)
    text = keep.JOB.read_text(encoding="utf-8")
    for command in ("docs", "faults"):
        assert f"`keep.py {command} --token <token>`" in text
        assert keep.main([command, "--token", token]) == 0
        assert keep.main([command, "--token", "wrong"]) == 1


def test_a_valid_name_with_unusual_characters_is_listed_and_a_line_feed_is_not(token, capsys):
    odd = "rules/no\u00a0break caf\u00e9 \U0001F600 a b.md"
    fake = Fake()
    fake.files["one"] = [odd, "rules/bad\nname.md"]
    fake.files["two"] = []
    keep_rotation.show_documents(LISTING, fake, token)
    out = capsys.readouterr().out
    assert shlex.split(out.split("\n")[0]) == ["one", odd, A]
    assert "not checked: one: 'rules/bad\\nname.md': a control character" in out
    assert keep.main(["docs-read", "one", odd, A, "--token", token]) == 0
    assert ("one", odd) not in due(fake)


@pytest.mark.planted("skills/repo-health/scripts/keep.py", 'command.add_argument("--token", help="records',
                     'command.add_argument("--token", default=os.environ.get("KEEP_RUN_TOKEN"), help="records')
@pytest.mark.parametrize("command", ["docs", "faults"])
def test_a_token_in_the_environment_records_no_turn(token, monkeypatch, command):
    monkeypatch.setattr(keep_look, "Reader", Fake)
    monkeypatch.setenv("KEEP_RUN_TOKEN", token)
    before = keep_log.read()
    assert keep.main([command]) == 0
    assert keep_log.read() == before
    assert keep.main([command, "--token", token]) == 0
    assert [row["kind"] for row in keep_log.read()[len(before):]] == [f"{command}_listed"]
