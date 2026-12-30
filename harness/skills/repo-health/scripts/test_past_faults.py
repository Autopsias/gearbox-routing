"""past_faults.py on a real small git repo: a known catch, a known chance hit, and every way to a false zero."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import past_faults  # noqa: E402

CHECK = f"""{sys.executable} -c "
import os,sys
for d,_,fs in os.walk(sys.argv[1]):
    for f in fs:
        for i,l in enumerate(open(os.path.join(d,f)),1):
            for w in ('pkill','TODO'):
                if w in l: print(os.path.join(d,f)+':'+str(i)+': '+w+' found')
" {{root}}"""


def commit(repo, title, day, **files):
    for name, body in files.items():
        (repo / name.replace("_", ".")).write_text(body, "utf-8")
    env = {**os.environ, "GIT_COMMITTER_DATE": f"2026-01-{day:02}T00:00:00Z", "GIT_AUTHOR_DATE": f"2026-01-{day:02}T00:00:00Z"}
    for args in (["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@t.invalid", "commit", "-qm", title, "--no-verify"]):
        subprocess.run(["git", "-C", str(repo), *args], check=True, env=env)


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    base = tmp_path_factory.mktemp("past")
    repo, d = base / "repo", base / "out"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    commit(repo, "feat: start", 1, a_sh="echo a\npkill node\n", b_sh="TODO\nx=1\n")
    commit(repo, "fix: do not kill by name", 2, a_sh="echo a\nkill 1\n")
    commit(repo, "fix: x is 2", 3, b_sh="x=2\n", c_sh="TODO\n")
    commit(repo, "docs: no code", 4, README_md="hi\n")
    commit(repo, "feat: again", 5, a_sh="echo a\nkill 1\npkill node\n")
    commit(repo, "fix: again", 6, a_sh="echo a\nkill 1\nkill 2\n")
    assert past_faults.main(["list", "--repo", str(repo), "--ref", "HEAD", "--dir", str(d), "--hidden-share", "0.34"]) == 0
    for part in ("older", "hidden"):
        past_faults.main(["corpus", "--repo", str(repo), "--dir", str(d), "--part", part])
    return repo, d


@pytest.fixture
def work(built, tmp_path):
    return built[0], Path(shutil.copytree(built[1], tmp_path / "out"))


def score(d, *more, check=CHECK):
    return past_faults.main(["score", "--dir", str(d), "--check", check, *more])


def test_a_reaction_counts_only_after_a_verdict(work, capsys):
    _, d = work
    sha = json.loads((d / "older.json").read_text())[0]["sha"][:10]
    assert score(d, "--pack", str(d / "pack")) == 0
    out = capsys.readouterr().out
    assert "pkill: caught 0, reacts 1, not judged 1" in out and "TODO" not in out     # that repair only moved the TODO line
    assert json.loads((d / "pack").read_text())["sha"] == sha
    (d / "judged-older.ndjson").write_text(json.dumps({"sha": sha, "rule": "pkill", "same": True}) + "\n")
    score(d)
    assert "older: caught 1 of 2 bugs, 0 reactions not judged, 0 trees not read" in capsys.readouterr().out


def test_each_mode_gives_the_same_answer_and_counts_today(work, capsys):
    repo, d = work
    assert score(d, "--each", "--today", str(repo)) == 0
    out = capsys.readouterr().out
    assert "pkill: caught 0, reacts 1" in out and "TODO: caught 0, reacts 0, not judged 0, reports today 1" in out


def test_hidden_part_prints_no_commit_and_no_rule(work, capsys):
    _, d = work
    score(d, "--part", "hidden")
    out = capsys.readouterr().out
    assert out.strip() == "hidden: caught 0 of 1 bugs, 1 reactions not judged, 0 trees not read"


def test_reader_rows_limit_the_part_to_real_bugs(work, capsys):
    _, d = work
    first, second = (r["sha"][:10] for r in json.loads((d / "older.json").read_text()))
    (d / "rows").mkdir()
    (d / "rows/older-1.ndjson").write_text("".join(json.dumps({"sha": s, "bug": b}) + "\n" for s, b in ((first, True), (second, False))))
    score(d)
    assert "of 1 bugs" in capsys.readouterr().out


@pytest.mark.parametrize("bad", ["false-tool-that-is-absent {root}", f"{sys.executable} -c 'raise SystemExit(2)'",
                                 f"{sys.executable} -c 'raise SystemExit(1)'"])
def test_a_check_that_did_not_run_is_an_error_not_a_zero(work, bad):
    _, d = work
    with pytest.raises(SystemExit, match="did not run"):
        score(d, check=bad)
    assert not (d / "scores.ndjson").exists()


def test_each_mode_names_the_trees_it_could_not_read(work, capsys):
    _, d = work
    assert score(d, "--each", check=f"{sys.executable} -c 'raise SystemExit(2)'") == 1
    assert "4 trees not read" in capsys.readouterr().out


def test_a_silent_check_warns(work, capsys):
    _, d = work
    score(d, check=f"{sys.executable} -c 'pass'")
    assert "WARNING: the check reported nothing" in capsys.readouterr().out


def test_the_border_never_moves(work):
    repo, d = work
    with pytest.raises(SystemExit, match="never moves"):
        past_faults.main(["list", "--repo", str(repo), "--ref", "HEAD", "--dir", str(d)])


def test_a_path_that_leaves_the_folder_is_refused(tmp_path, monkeypatch):
    (tmp_path / "older.json").write_text(json.dumps([{"sha": "a" * 40, "code": ["../../../../x.py"]}]), "utf-8")
    monkeypatch.setattr(past_faults, "git", lambda *a, **k: b"abc blob 1\nz\n" * 2)
    with pytest.raises(SystemExit, match="unsafe path"):
        past_faults.main(["corpus", "--repo", ".", "--dir", str(tmp_path)])
    assert not (tmp_path.parent / "x.py").exists()


def test_a_copied_repair_that_is_no_bug_never_counts(work, capsys):
    _, d = work
    first, second = (r["sha"][:10] for r in json.loads((d / "older.json").read_text())[:2])
    score(d, "--pack", str(d / "p"))
    (d / "judged-older.ndjson").write_text("".join(json.dumps({**json.loads(x), "same": True}) + "\n" for x in (d / "p").read_text().split("\n") if x))
    capsys.readouterr()
    score(d)
    assert "caught 1 of 2 bugs" in capsys.readouterr().out
    (d / "rows").mkdir()
    (d / "rows/older-1.ndjson").write_text("".join(json.dumps({"sha": s, "bug": s == second}) + "\n" for s in (first, second)))
    score(d)                                                    # the repair that was caught is no bug
    assert "caught 0 of 1 bugs" in capsys.readouterr().out


def test_tree_list_names_every_file_with_its_mode(work):
    repo, d = work
    past_faults.main(["corpus", "--repo", str(repo), "--dir", str(d), "--tree-list"])
    first = json.loads((d / "older.json").read_text())[0]["sha"][:10]
    assert (d / "corpus-older" / first / "before" / ".tree").read_text().split("\n")[:2] == ["100644 a.sh", "100644 b.sh"]


def test_a_changed_report_needs_a_new_verdict(work, capsys):
    _, d = work
    score(d, "--pack", str(d / "p"))
    row = {**json.loads((d / "p").read_text().split("\n")[0]), "same": True}
    for report, caught in ((row["report"], 1), ("another place: another text", 0)):
        (d / "judged-older.ndjson").write_text(json.dumps({**row, "report": report}) + "\n")
        capsys.readouterr()
        score(d)
        assert f"caught {caught} of 2 bugs, {1 - caught} reactions not judged" in capsys.readouterr().out
    assert [len(json.loads(x)["caught_shas"]) for x in (d / "scores.ndjson").read_text().split("\n") if x] == [0, 1, 0]


def test_a_repair_with_no_reader_answer_is_announced(work, capsys):
    _, d = work
    (d / "rows").mkdir()
    (d / "rows/older-1.ndjson").write_text(json.dumps({"sha": json.loads((d / "older.json").read_text())[0]["sha"][:10], "bug": True}) + "\n")
    score(d)
    assert "WARNING: 1 repairs of this part have no answer" in capsys.readouterr().out


def test_list_after_a_commit_leaves_out_earlier_repairs(work, tmp_path):
    repo, d = work
    first = json.loads((d / "older.json").read_text())[0]["sha"]
    past_faults.main(["list", "--repo", str(repo), "--ref", "HEAD", "--dir", str(tmp_path / "new"), "--after", first, "--hidden-share", "0"])
    assert first not in {r["sha"] for r in json.loads((tmp_path / "new/older.json").read_text())}
    assert len(json.loads((tmp_path / "new/older.json").read_text())) == 2
