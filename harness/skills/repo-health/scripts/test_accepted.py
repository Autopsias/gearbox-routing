"""Accepted risks, project-root detection, CI median, live-worktree skip (SK-01)."""
import itertools
import json
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import accepted
import health
from shape import detect_shape, tracked_files

TODAY = date(2026, 11, 8)


def row(kind="advisory", expired=False, fix=False, despite=False):
    return {"id": "ADV-1", "package": "pkg", "kind": kind, "reason": "r", "ruling": "R5",
            "accepted_on": "2026-11-07", "review_by": "2027-01-01",
            "expires": "2026-11-01" if expired else "2027-05-06",
            "fix_available": fix, "accept_despite_fix": despite}


@pytest.mark.parametrize("listed,expired,fix,despite,kind",
                         list(itertools.product([True, False], [True, False], [True, False],
                                                [True, False], ["advisory", "maintenance"])))
def test_accepted_matrix(listed, expired, fix, despite, kind):
    rows = [row(kind, expired, fix, despite)] if listed else []
    ident = "ADV-1" if kind == "advisory" else "pkg"
    acc, exp, open_ = accepted.classify(rows, [(kind, ident)], TODAY)
    should_accept = listed and not expired and (not fix or despite)
    assert bool(acc) == should_accept
    assert open_ == ([] if should_accept else [(kind, ident)])
    assert bool(exp) == (listed and expired and not should_accept)
    if should_accept:
        assert "accepted (R5)" in accepted.detail(acc, exp, open_)
    if exp:
        assert "expired 2026-11-01" in accepted.detail(acc, exp, open_)


def test_kind_must_match_and_wrong_ident_stays_open():
    assert accepted.classify([row("advisory")], [("maintenance", "pkg")], TODAY)[2]
    assert accepted.classify([row("advisory")], [("advisory", "OTHER")], TODAY)[2]


def git(repo, *a):
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *a], cwd=repo,
                   check=True, capture_output=True)


def make(tmp_path, files):
    repo = tmp_path / "r"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    for f, body in files.items():
        (repo / f).parent.mkdir(parents=True, exist_ok=True)
        (repo / f).write_text(body)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "init")
    return repo


def test_rows_file_schema_and_cli(tmp_path):
    bad = {"id": "x"}
    repo = make(tmp_path, {"pyproject.toml": "[project]\nname='a'\n", "a.py": "x=1\n",
                           ".claude/health/accepted-risks.json": json.dumps(
                               [row(expired=False), bad])})
    out = accepted.helper_command("accepted", repo, ["advisory:ADV-1", "advisory:NOPE"])
    assert out["open"] == [["advisory", "NOPE"]] or out["open"] == [("advisory", "NOPE")]
    assert not out["all_accepted"] and "row 1 ignored" in out["detail"]
    ok = accepted.helper_command("accepted", repo, ["advisory:ADV-1"])
    assert ok["all_accepted"] and "accepted (R5)" in ok["detail"]


def test_broken_file_is_named_not_empty(tmp_path):
    repo = make(tmp_path, {"a.py": "x=1\n", ".claude/health/accepted-risks.json": "{nope"})
    out = accepted.helper_command("accepted", repo, ["advisory:ADV-1"])
    assert not out["all_accepted"] and "unreadable" in out["detail"]


def test_project_dir_found_under_apps_api_and_probes_run_there(tmp_path):
    repo = make(tmp_path, {"apps/api/pyproject.toml": "[project]\nname='a'\n",
                           "apps/api/app.py": "x=1\n", "README.md": "x\n",
                           ".github/workflows/ci.yml": "name: ci\non: push\n"})
    venv = repo / "apps/api/.venv/lib/python3.12/site-packages"
    venv.mkdir(parents=True)
    shape = detect_shape(repo, tracked_files(repo))
    assert accepted.project_dir(shape["manifests"]) == "apps/api"
    assert accepted.site_packages(repo, "apps/api") == str(venv)
    probes = {c["id"]: c["detail"] for c in health.pending_checks(repo, shape)}
    assert "cd apps/api && python3" in probes["sec.supply-chain"]
    assert f"pip-audit --path {venv}" in probes["sec.dep-vulns"]
    assert "startedAt,updatedAt" in probes["ci.wall-clock"]
    assert accepted.helper_command("project", repo, []) == {"dir": "apps/api",
                                                           "site_packages": str(venv)}


@pytest.mark.parametrize("found,want", [(None, "run: uvx pip-audit --path "),
                                        ("/bin/pip-audit", "run: pip-audit --path ")])
def test_audit_command_can_run_without_an_installed_pip_audit(tmp_path, monkeypatch, found, want):
    repo = make(tmp_path, {"pyproject.toml": "[project]\nname='a'\n", "a.py": "x=1\n"})
    (repo / ".venv/lib/python3.12/site-packages").mkdir(parents=True)
    monkeypatch.setattr(accepted.shutil, "which", lambda _name: found)
    shape = detect_shape(repo, tracked_files(repo))
    probes = {c["id"]: c["detail"] for c in health.pending_checks(repo, shape)}
    assert probes["sec.dep-vulns"].startswith(want)


def test_root_project_has_no_cd(tmp_path):
    repo = make(tmp_path, {"pyproject.toml": "[project]\nname='a'\n", "a.py": "x=1\n"})
    shape = detect_shape(repo, tracked_files(repo))
    sc = {c["id"]: c["detail"] for c in health.pending_checks(repo, shape)}["sec.supply-chain"]
    assert "cd " not in sc


def test_ci_probe_uses_real_gh_fields_and_median():
    runs = [{"conclusion": "success", "startedAt": "2026-11-08T10:00:00Z",
             "updatedAt": f"2026-11-08T10:{m:02d}:00Z"} for m in (5, 10, 30)]
    runs.append({"conclusion": "failure", "startedAt": "2026-11-08T10:00:00Z",
                 "updatedAt": "2026-11-08T11:00:00Z"})
    assert accepted.median_minutes(runs) == 10.0
    assert accepted.median_minutes([]) is None
    src = (Path(__file__).parent / "probes.py").read_text()
    assert "startedAt,updatedAt,conclusion,workflowName" in src and "durationMs" not in src
    assert "durationMs" not in (Path(__file__).parent.parent / "SKILL.md").read_text()


def test_unmerged_work_skips_live_worktree_branches(tmp_path):
    repo = make(tmp_path, {"a.py": "x=1\n"})
    for b in ("stale", "plan/live"):
        git(repo, "checkout", "-q", "-b", b)
        (repo / f"{b.replace('/', '_')}.txt").write_text(b)
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", b)
    git(repo, "checkout", "-q", "main")
    git(repo, "worktree", "add", "-q", str(tmp_path / "wt"), "plan/live")
    c = health.hyg_unmerged_work(repo)
    assert "stale" in c["detail"] and "plan/live" not in c["detail"].split("(")[0]
    assert "1 branches skipped: live plan worktrees" in c["detail"]


def test_unsafe_manifest_folder_is_rejected_and_paths_quoted(tmp_path):
    repo = make(tmp_path, {"a;touch x/pyproject.toml": "[project]\nname='a'\n",
                           "a;touch x/app.py": "x=1\n"})
    shape = detect_shape(repo, tracked_files(repo))
    assert accepted.project_dir(shape["manifests"]) is None
    probes = {c["id"]: c["detail"] for c in health.pending_checks(repo, shape)}
    assert "touch" not in probes["sec.supply-chain"] and "touch" not in probes["sec.dep-vulns"]
    assert accepted.cd_prefix("a b") == "cd 'a b' && "
    venv = repo / "x y/.venv/lib/python3.12/site-packages"
    venv.mkdir(parents=True)
    cmd = accepted.audit_commands(repo, {"py": ["a.py"], "manifests": []}, "x y")[0]
    assert "--path '" in cmd and "cd 'x y' &&" in cmd


def test_deeply_nested_accepted_risks_is_refused_not_a_crash(tmp_path):
    repo = make(tmp_path, {"a.py": "x=1\n", ".claude/health/accepted-risks.json":
                           "[" * 100000 + "]" * 100000})
    rows, problems = accepted.load_rows(repo)
    assert rows == [] and "unreadable" in problems[0]


# ---------- hyg.todo-density: only a marker that opens a comment ----------

def test_todo_counts_only_the_start_of_a_comment(tmp_path):
    repo = make(tmp_path, {
        "a.py": "# TODO one\nx = 1  #FIXME two\n## XXX three\n"
                "STATUS = 'TODO'\n# moves TODO to DOING\nTODO = 1\n",
        "b.ts": "// TODO four\n/* FIXME five */\n/**\n * XXX six\n */\n"
                "const s = 'TODO';\nconst n = 2 * TODO;\n"})
    row = {c["id"]: c for c in health.hyg_docs(repo)}["hyg.todo-density"]
    assert row["detail"] == "6 TODO/FIXME markers in source"


def todo_row(tmp_path, files):
    return {c["id"]: c for c in health.hyg_docs(make(tmp_path, files))}["hyg.todo-density"]


def test_todo_inside_a_string_or_expression_is_not_a_comment(tmp_path):
    row = todo_row(tmp_path, {
        "a.py": 's = "# TODO in a string"\nn = a // TODO\nd = """\n# TODO in a docstring\n"""\n',
        "b.js": "const u = '// TODO';\nconst t = `\n * FIXME\n`;\nconst v = \"/* XXX */\";\n"})
    assert row["detail"] == "0 TODO/FIXME markers in source"


def test_todo_in_a_file_that_cannot_be_parsed_still_counts(tmp_path):
    row = todo_row(tmp_path, {"bad.py": 'x = """\nTODO\n'})
    assert row["detail"].startswith("1 TODO/FIXME markers in source (1 files not parsed"), row
    assert "bad.py" in row["detail"]


@pytest.mark.parametrize("body,count,parsed", [
    ('const s = "a\\\n// TODO b\\\r\n// TODO c";\n', 0, True),       # continued string
    ("const t = `a\\\n// TODO`;\n", 0, True),                       # continued template
    ("const r = /[`'/*]/g;\n// TODO\nconst q = /`/;\n", 1, True),   # openers in a regex
    ("const n = a! / 2; // TODO\n", 1, True),                       # a division, no regex
    ("const u = `${a ? `http://x` : ''}`;\n// TODO\n", 1, False),   # nested template
    ("if (a) /`/.test(b);\n// TODO\n", 1, False),                   # regex after ")"
    ("/* open\n// TODO\n", 1, False)])
def test_js_that_is_not_understood_never_hides_a_marker(tmp_path, body, count, parsed):
    detail = todo_row(tmp_path, {"a.ts": body})["detail"]
    assert detail.startswith(f"{count} TODO/FIXME markers in source"), detail
    assert ("a.ts" not in detail) == parsed, detail


def test_a_source_file_that_cannot_be_read_is_named_not_zero(tmp_path):
    repo = make(tmp_path, {"a.py": "# TODO\n", "locked.py": "# TODO\n"})
    (repo / "locked.py").chmod(0)
    row = {c["id"]: c for c in health.hyg_docs(repo)}["hyg.todo-density"]
    assert row["status"] == "warn" and row["detail"].startswith("1 TODO/FIXME markers"), row
    assert "could not be read" in row["detail"] and "locked.py" in row["detail"], row
    # git grep listed it, then it went away
    total, _, unread, missed = accepted.count_todos(repo, 0, "a.py\0gone.py\0")
    assert total == 1 and unread == ["gone.py (FileNotFoundError)"] and "gone.py" in missed


# ---------- hyg.unmerged-work: a merged pull request at the same commit ----------

LEFT_NONE = "no branch left out"


def branch_repo(tmp_path, monkeypatch, url="https://github.com/o/r.git", names=("done", "open")):
    repo = make(tmp_path, {"a.py": "x=1\n"})
    heads = {}
    for b in names:
        git(repo, "checkout", "-q", "-b", b, "main")
        git(repo, "commit", "-qm", b, "--allow-empty")
        heads[b] = subprocess.check_output(["git", "rev-parse", b], cwd=repo, text=True).strip()
    git(repo, "checkout", "-q", "main")
    git(repo, "remote", "add", "origin", url)
    git(repo, "update-ref", "refs/remotes/origin/main", "main")
    git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "git").symlink_to(shutil.which("git"))
    monkeypatch.setenv("PATH", str(bin_))
    return repo, heads, bin_


def fake_gh(bin_, body):
    (bin_ / "gh").write_text("#!/bin/sh\n" + body + "\n")
    (bin_ / "gh").chmod(0o755)


def answer(bin_, *rows):
    out = json.dumps([{"headRefName": n, "headRefOid": o, "baseRefName": b} for n, o, b in rows])
    fake_gh(bin_, f"echo \"$@\" >> '{bin_}/calls'\necho '{out}'")


def test_merged_at_the_same_commit_is_left_out(tmp_path, monkeypatch):
    repo, heads, bin_ = branch_repo(tmp_path, monkeypatch)
    answer(bin_, ("done", heads["done"], "main"), ("open", "0" * 40, "main"),
           ("other-name", heads["open"], "main"))
    c = health.hyg_unmerged_work(repo)
    assert c["status"] == "warn" and c["detail"].startswith("unmerged branches: open; stashes: 0")
    assert "1 branches left out" in c["detail"]
    assert (bin_ / "calls").read_text().splitlines() == [
        "pr list --repo github.com/o/r --state merged --limit 5000 "
        "--json headRefName,headRefOid,baseRefName"]
    answer(bin_, ("done", heads["done"], "main"), ("open", heads["open"], "main"))
    c = health.hyg_unmerged_work(repo)
    assert c["status"] == "pass" and "2 branches left out" in c["detail"]


def test_merge_into_other_base_still_counts(tmp_path, monkeypatch):
    repo, heads, bin_ = branch_repo(tmp_path, monkeypatch, names=("done",))
    answer(bin_, ("done", heads["done"], "release"))
    c = health.hyg_unmerged_work(repo)
    assert c["status"] == "warn" and "0 branches left out" in c["detail"]


@pytest.mark.parametrize("body,why", [
    (None, "gh could not run"), ("exit 1", "gh failed"), ("echo nope", "bad answer"),
    ("echo '{}'", "bad answer"), ("echo '[{\"headRefName\": \"done\"}]'", "bad answer"),
    ("exec /bin/sleep 5", "timed out"), ("LIMIT", "filled the limit")])
def test_a_gh_problem_leaves_nothing_out(tmp_path, monkeypatch, body, why):
    repo, heads, bin_ = branch_repo(tmp_path, monkeypatch, names=("done",))
    if body == "LIMIT":
        monkeypatch.setattr(accepted, "GH_LIMIT", 1)
        answer(bin_, ("done", heads["done"], "main"))
    elif body:
        fake_gh(bin_, body)
    if why == "timed out":
        monkeypatch.setattr(accepted, "GH_TIMEOUT", 0.5)
    c = health.hyg_unmerged_work(repo)
    assert c["status"] == "warn" and "unmerged branches: done" in c["detail"]
    assert why in c["detail"] and LEFT_NONE in c["detail"]


def test_an_unknown_default_branch_leaves_nothing_out(tmp_path, monkeypatch):
    repo, heads, bin_ = branch_repo(tmp_path, monkeypatch, names=("done",))
    git(repo, "symbolic-ref", "--delete", "refs/remotes/origin/HEAD")
    answer(bin_, ("done", heads["done"], "main"))
    c = health.hyg_unmerged_work(repo)
    assert c["status"] == "warn" and "unmerged branches: done" in c["detail"]
    assert "origin/HEAD is not set" in c["detail"] and LEFT_NONE in c["detail"]


@pytest.mark.parametrize("url,names", [("https://gitlab.com/o/r.git", ("done",)),
                                       ("git@github.com:o/r.git", ())])
def test_gh_is_not_asked_without_github_or_branches(tmp_path, monkeypatch, url, names):
    repo, _, bin_ = branch_repo(tmp_path, monkeypatch, url=url, names=names)
    answer(bin_)
    assert "left out" not in health.hyg_unmerged_work(repo)["detail"]
    assert not (bin_ / "calls").exists()


def test_a_branch_name_that_starts_with_plus_keeps_it(tmp_path, monkeypatch):
    repo, heads, bin_ = branch_repo(tmp_path, monkeypatch, names=("done", "+done"))
    answer(bin_, ("done", heads["done"], "main"))
    c = health.hyg_unmerged_work(repo)
    assert c["status"] == "warn", c
    assert c["detail"].startswith("unmerged branches: +done; stashes: 0"), c


def test_a_branch_name_keeps_its_unusual_spaces(tmp_path, monkeypatch):
    odd = ("\u00a0done", "done\u00a0", "done\u2028x")
    repo, heads, bin_ = branch_repo(tmp_path, monkeypatch, names=("done", *odd))
    answer(bin_, *((n, c, "main") for n, c in heads.items() if n == "done"),
           *(("done", heads[n], "main") for n in odd))
    c = health.hyg_unmerged_work(repo)
    assert "1 branches left out" in c["detail"] and all(n in c["detail"] for n in odd), c
    git(repo, "worktree", "add", "-q", str(tmp_path / "wt"), "done\u00a0")
    assert accepted.live_worktree_branches(repo) == {"done\u00a0"}


def test_a_tag_called_main_does_not_hide_a_branch(tmp_path, monkeypatch):
    repo, heads, bin_ = branch_repo(tmp_path, monkeypatch, names=("done",))
    git(repo, "tag", "main", "done")
    git(repo, "checkout", "-q", "--detach", "refs/heads/main")
    answer(bin_)
    assert "unmerged branches: done;" in health.hyg_unmerged_work(repo)["detail"]


def test_gh_is_asked_about_origin_whatever_the_environment_says(tmp_path, monkeypatch):
    repo, heads, bin_ = branch_repo(tmp_path, monkeypatch, names=("done",))
    monkeypatch.setenv("GH_REPO", "other/repo")
    monkeypatch.setenv("GH_HOST", "github.example.com")
    fake_gh(bin_, f"echo \"$GH_REPO|$GH_HOST|$3 $4\" > '{bin_}/calls'\necho '[]'")
    assert "unmerged branches: done" in health.hyg_unmerged_work(repo)["detail"]
    assert (bin_ / "calls").read_text() == "||--repo github.com/o/r\n"


@pytest.mark.parametrize("url", [
    "https://github.com/o/r", "https://user:pw@github.com/o/r.git/", "git@github.com:o/r.git",
    "ssh://git@ssh.github.com:443/o/r.git", "https://GitHub.com/o/r.git"])
def test_the_origin_repository_is_read_from_its_address(url):
    found = accepted.GITHUB_REPO.fullmatch(url)
    assert found and found[1] == "o/r"


@pytest.mark.parametrize("url", [
    "git@github-work:o/r.git", "https://github.com/o", "https://example.com/github.com/o/r",
    "https://github.com.example.com/o/r", "https://x/@github.com/o/r", "TWO"])
def test_an_origin_that_is_not_one_known_repository_leaves_nothing_out(tmp_path, monkeypatch, url):
    first = "https://github.com/o/r" if url == "TWO" else url
    repo, heads, bin_ = branch_repo(tmp_path, monkeypatch, url=first, names=("done",))
    if url == "TWO":
        git(repo, "remote", "set-url", "--add", "origin", "https://github.com/o/fork")
    answer(bin_, ("done", heads["done"], "main"))
    c = health.hyg_unmerged_work(repo)
    assert c["status"] == "warn" and "unmerged branches: done" in c["detail"], c
    assert "origin is not one github.com" in c["detail"] and LEFT_NONE in c["detail"], c
    assert not (bin_ / "calls").exists()


# ---------- hyg.large-files: accepted sizes ----------

BIG = 5_000_001


def large_row(path="log.ndjson", max_bytes=BIG, expires="2999-01-01", **extra):
    return {**row("large-file"), "id": path, "package": "", "expires": expires,
            "max_bytes": max_bytes, **extra}


def large_check(tmp_path, rows, files=("log.ndjson",)):
    repo = make(tmp_path, {**{f: "x" * BIG for f in files},
                           ".claude/health/accepted-risks.json": json.dumps(rows)})
    return list(health.hyg_junk(repo, list(files)))[1]


def test_accepted_large_file_passes_and_is_named(tmp_path):
    c = large_check(tmp_path, [large_row()])
    assert c["status"] == "pass" and "accepted: log.ndjson (R5, up to" in c["detail"], c


def test_large_file_above_its_accepted_size_warns(tmp_path):
    c = large_check(tmp_path, [large_row(max_bytes=BIG - 1)])
    assert c["status"] == "warn" and "over 5 MB: log.ndjson" in c["detail"], c
    assert f"above its accepted {BIG - 1}" in c["detail"], c


@pytest.mark.parametrize("rows,why", [
    ([large_row(expires="2000-01-01")], "expired 2000-01-01"),
    ([large_row(path="other.ndjson")], "over 5 MB"),
    ([large_row(max_bytes="9999999")], "schema mismatch"),
    ([large_row(max_bytes=True)], "schema mismatch"),
    ([{**row("advisory"), "max_bytes": BIG}], "schema mismatch"),
    ([{k: v for k, v in large_row().items() if k != "max_bytes"}], "schema mismatch"),
    ([large_row(), large_row(max_bytes="9999999")], "also has a broken row")])
def test_large_row_that_accepts_nothing(tmp_path, rows, why):
    c = large_check(tmp_path, rows)
    assert c["status"] == "warn" and why in c["detail"], c


@pytest.mark.parametrize("limits", [(BIG - 1, BIG), (BIG, BIG - 1)])
def test_two_rows_for_one_file_accept_nothing(tmp_path, limits):
    c = large_check(tmp_path, [large_row(max_bytes=n) for n in limits])
    assert c["status"] == "warn" and "log.ndjson has 2 rows" in c["detail"], c
    assert "accepted:" not in c["detail"], c


def test_one_accepted_and_one_open_large_file(tmp_path):
    c = large_check(tmp_path, [large_row()], files=("log.ndjson", "new.bin"))
    assert c["status"] == "warn" and c["detail"].startswith("over 5 MB: new.bin"), c
    assert "accepted: log.ndjson (R5, up to" in c["detail"], c
