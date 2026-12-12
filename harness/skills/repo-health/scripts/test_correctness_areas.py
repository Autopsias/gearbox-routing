"""correctness_areas.py on small real git repos. Only HOME is replaced."""
import json
import os
import subprocess
import time

import pytest

import correctness_areas as ca
import trust_ladder

GIT_ENV = ("-c", "user.email=t@t", "-c", "user.name=t", "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null")


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    return tmp_path


def git(repo, *args):
    return subprocess.run(["git", *GIT_ENV, "-C", str(repo), *args], check=True, capture_output=True,
                          text=True).stdout.strip()


def commit(repo, files, msg="add"):
    for name, text in files.items():
        p = repo / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", msg)
    return git(repo, "rev-parse", "HEAD")


def repo_with(tmp, files, name="repo"):
    repo = tmp / name
    repo.mkdir()
    git(repo, "init", "-q")
    commit(repo, files)
    return repo


def notes(tmp, **texts):
    d = tmp / "notes"
    d.mkdir()
    for name, text in texts.items():
        (d / f"{name}.md").write_text(text)
    return d


WORD = "# keeps one invariant\n"
FILES = {"src/ingest/content_dedup.py": WORD, "src/other/dedup_marker.py": WORD, "src/net/client.py": WORD,
         "src/ui/plain.py": "x = 1\n", "tests/test_content_dedup.py": WORD, "vendor/dedup_x.py": WORD,
         "src/gen/dedup_gen.py": "# @generated invariant\n"}


def test_lessons_pick_marked_source_files_joined_by_a_name_word(home):
    repo = repo_with(home, FILES)
    memory = notes(home, a="`content_dedup.py` and dedup_marker.py, plain.py, test_content_dedup.py, dedup_x.py, "
                           "dedup_gen.py", b="see src/ingest/content_dedup.py and client.py")
    r = ca.propose(repo, memory)
    assert r["sources"] == ["lessons"] and r["notes"] == 2
    top = r["areas"][0]
    assert top["name"] == "dedup" and top["files"] == ["src/ingest/content_dedup.py", "src/other/dedup_marker.py"]
    assert top["evidence"]["notes"] == ["a.md", "b.md"]
    assert [a["name"] for a in r["areas"]] == ["dedup", "client"]        # plain.py holds no lesson word


@pytest.mark.parametrize("name,lesson_areas", [("store.py", []), ("b/store.py", [["src/b/store.py"]])])
def test_a_name_shared_with_a_file_of_an_invariants_area_stays_ambiguous(home, name, lesson_areas):
    repo = repo_with(home, {"src/a/store.py": WORD, "src/b/store.py": WORD,
                            ".claude/invariants.md": "## a\npaths: src/a\n"})
    r = ca.propose(repo, notes(home, a=f"{name} loses rows silently"))
    assert [a["files"] for a in r["areas"] if a["source"] == "lessons"] == lesson_areas


def test_claude_md_and_adr_files_are_lessons_and_a_shared_folder_joins(home):
    repo = repo_with(home, {"src/q/alpha.py": WORD, "src/q/beta.py": WORD, "CLAUDE.md": "alpha.py\n",
                            "docs/adr/001.md": "beta.py\n", "docs/other.md": "gamma.py\n", "src/z/gamma.py": WORD})
    r = ca.propose(repo)
    assert [(a["name"], a["files"]) for a in r["areas"]] == [("q", ["src/q/alpha.py", "src/q/beta.py"])]
    assert r["memory_dir"] is None and r["notes"] is None and "null" in ca.format_report(r)


def test_without_lessons_only_fix_commits_that_change_source_count(home):
    repo = repo_with(home, {"src/a.py": "1", "src/b.py": "1", "tests/test_a.py": "1", "README.md": "1"})
    commit(repo, {"src/a.py": "2", "tests/test_a.py": "2"}, "fix: a")
    commit(repo, {"README.md": "2", "tests/test_a.py": "3"}, "fix: docs and tests only")
    commit(repo, {"src/b.py": "2"}, "feat: b")                          # control: not a fix
    r = ca.propose(repo)
    assert r["sources"] == ["fix history"]
    assert [a["files"] for a in r["areas"]] == [["src/a.py"]] and r["areas"][0]["evidence"]["commits_count"] == 1


def test_fix_history_and_long_blobs_in_notes(home):
    repo = repo_with(home, {"src/a.py": "1", "src/ção.py": "1"})
    commit(repo, {"src/a.py": "2", "src/ção.py": "2"}, "fix: both")
    assert set(ca.fix_files(repo, {"src/a.py", "src/ção.py"})) == {"src/a.py", "src/ção.py"}
    start = time.process_time()                                       # CPU time of the search alone
    assert ca.NAMED_FILE.findall("A" * 200_000 + " ./src/a.py.bak") == ["./src/a.py"]
    assert time.process_time() - start < 10                           # quadratic: about 2 minutes


def test_at_most_three_areas_of_fifteen_files(home):
    files = {f"src/d{i}/f{i}q.py": WORD for i in range(5)}
    files |= {f"src/big/dedup_{i:02}.py": WORD for i in range(17)}
    repo = repo_with(home, files)
    r = ca.propose(repo, notes(home, a=" ".join(files)))
    assert len(r["areas"]) == 3 and len(r["areas"][0]["files"]) == 15


def test_linked_worktree_uses_the_main_checkouts_notes(home):
    repo = repo_with(home, FILES)
    memory = trust_ladder.default_memory_dir(repo)
    memory.mkdir(parents=True)
    (memory / "n.md").write_text("content_dedup.py")
    git(repo, "worktree", "add", "-q", "--detach", str(home / "wt"))
    r = ca.propose(home / "wt")
    assert r["memory_dir"] == str(memory) and r["areas"][0]["files"] == ["src/ingest/content_dedup.py"]


def with_invariants(home):
    repo = repo_with(home, {"src/a/one.py": "1", "src/b/two.py": "1", "src/c/new.py": "1"})
    base = git(repo, "rev-parse", "HEAD")
    commit(repo, {"src/b/two.py": "2"}, "change b")
    commit(repo, {".claude/invariants.md":
                  f"# title\n\n## quiet\npaths: src/a\nlast-proof: 2026-12-01 {base}\n\n<!-- a\nnote -->\n"
                  f"- INV-1: holds (src/a/one.py:1)\n\n## changed\npaths: src/b\nlast-proof: 2026-12-01 {base}\n"
                  "## never\npaths: src/c\n"})
    return repo


def test_invariant_areas_that_changed_or_were_never_proven_come_first(home):
    r = ca.propose(with_invariants(home))
    assert [(a["name"], a["last"]) for a in r["areas"]] == [("changed", False), ("never", False), ("quiet", True)]
    assert r["areas"][2]["evidence"]["last_proof"] == "2026-12-01"


def log_run(repo, **row):
    ca.root_dir().mkdir(parents=True, exist_ok=True)
    base = {"row": "add", "date": "2026-12-04", "run": "r1", "repo_key": ca.root_commits(repo)[0],
            "repo_roots": ca.root_commits(repo), "area": "dedup",
            "paths": ["src/ingest", "src/other"], "commit": git(repo, "rev-parse", "HEAD"), "kind": "real",
            "completed": True, "status": "ok", "model": "opus", "usd": 1.0, "minutes": 1,
            "counts": {"proven": 0, "could_not_test": 0}}
    (ca.root_dir() / "runs.ndjson").write_text(json.dumps({**base, **row}) + "\n")


@pytest.mark.parametrize("row,last", [
    ({}, True), ({"paths": ["src/ingest"]}, False), ({"kind": "eval"}, False), ({"completed": False}, False),
    ({"repo_key": "other", "repo_roots": ["other"]}, False),
])
def test_area_with_a_quiet_run_and_no_change_is_ranked_last(home, row, last):
    repo = repo_with(home, FILES)
    memory = notes(home, a="content_dedup.py dedup_marker.py", b="content_dedup.py client.py")
    log_run(repo, **row)
    r = ca.propose(repo, memory)
    assert [a["name"] for a in r["areas"]] == (["client", "dedup"] if last else ["dedup", "client"])
    assert ("completed run of 2026-12-04" in ca.format_report(r)) is last


def test_a_changed_file_since_the_run_keeps_the_rank(home):
    repo = repo_with(home, FILES)
    log_run(repo)
    commit(repo, {"src/ingest/content_dedup.py": WORD + "y = 2\n"})
    r = ca.propose(repo, notes(home, a="content_dedup.py client.py", b="content_dedup.py"))
    assert r["areas"][0]["name"] == "content_dedup" and not r["areas"][0]["last"]


GOOD = "## a\npaths: src\n- INV-1: holds (src/x.py:1)\n"


def write(tmp, text):
    (tmp / ".claude").mkdir(exist_ok=True)
    (tmp / ".claude" / "invariants.md").write_text(text)


@pytest.mark.parametrize("text,where", [
    (GOOD + "- INV-2: no location\n", ":4:"),
    (GOOD + "some prose\n", ":4:"),
    (GOOD + "# a heading inside\n", ":4:"),
    (GOOD + "<!-- c --> trailing\n", ":4:"),
    (GOOD + "<!-- never closed\n", "never closed"),
    (GOOD + "- INV-2: out (../x.py:1)\n", ":4:"),
    ("## a\npaths: /etc\n", ":2:"),
    ("## a\npaths: src/../..\n", ":2:"),
    ("## a\npaths: src\nlast-proof: yesterday\n", ":3:"),
    ("## a\npaths: src\n## a\npaths: src\n", ":3:"),
    ("## a\n", "no paths"),
    ("test: pytest\n", "no area"),
    ("", "no area"),
    ("## a\npaths: src <!-- the code -->\n", ":2:"),
    ("## a\npaths: src # the code\n", ":2:"),
    ("## a <!-- c -->\npaths: src\n", ":1:"),
    ("test: pytest {tests} # fast\n" + GOOD, ":1:"),
    ("test: pytest {tests} <!-- fast -->\n" + GOOD, ":1:"),
    ("read: .venv # deps\n" + GOOD, ":1:"),
    ("read: .venv <!-- deps -->\n" + GOOD, ":1:"),
    ("read:\n" + GOOD, ":1:"),
    ("## a\npaths: srx\n", "'srx' matches no tracked file"),
    ("## a\npaths: src, src/x\n", "'src/x' matches no tracked file"),
    ("## a\npaths: src/*.py\n", "matches no tracked file"),
])
def test_parse_rejects_malformed_invariant_in_valid_area(home, text, where):
    repo = repo_with(home, {"src/x.py": "1"})
    write(repo, text)
    with pytest.raises(ca.InvariantsError, match=where):
        ca.parse_invariants(repo)


def test_parse_accepts_the_interface_shapes_and_a_missing_file(home):
    assert ca.parse_invariants(home)["areas"] == {}
    repo = repo_with(home, {"src/x.py": "1"})
    write(repo, "test: pytest -k 'a#b' {tests}\nread: {repo}/.venv, /srv/x\n\n"
          + GOOD.replace("src\n", "./src/\n").replace("holds", "no <!-- # in output") + "\n<!-- ok -->\n")
    cfg = ca.parse_invariants(repo)
    assert cfg["read"] == ["{repo}/.venv", "/srv/x"] and cfg["areas"]["a"]["invariants"][0]["id"] == "INV-1"
    assert cfg["areas"]["a"]["paths"] == ["src"]


def test_a_shallow_clone_is_a_named_error(home, capsys):
    repo = repo_with(home, FILES)
    commit(repo, {"x.py": "1"})
    subprocess.run(["git", "clone", "-q", "--depth", "1", f"file://{repo}", str(home / "s")], check=True)
    assert ca.main([str(home / "s")]) == 2 and "shallow" in capsys.readouterr().err


@pytest.mark.parametrize("at", ["file", "folder"])
def test_a_linked_invariants_file_or_claude_folder_is_refused_and_never_quoted(home, at):
    repo = repo_with(home, {"src/x.py": "1"})
    outside = home / "outside"
    outside.mkdir()
    (outside / "invariants.md").write_text("OUTSIDE-TEXT line\n")
    if at == "file":
        (repo / ".claude").mkdir()
        (repo / ".claude" / "invariants.md").symlink_to(outside / "invariants.md")
    else:
        (repo / ".claude").symlink_to(outside)
    with pytest.raises(ca.InvariantsError) as e:
        ca.parse_invariants(repo)
    assert "refused" in str(e.value) and "OUTSIDE-TEXT" not in str(e.value), str(e.value)


def test_an_invariants_path_that_is_not_a_regular_file_is_a_named_error(home):
    repo = repo_with(home, {"src/x.py": "1"})
    (repo / ".claude").mkdir()
    os.mkfifo(repo / ".claude" / "invariants.md")             # O_NONBLOCK: a pipe never hangs the read
    with pytest.raises(ca.InvariantsError, match="invariants.md: refused.*not a regular file"):
        ca.parse_invariants(repo)
