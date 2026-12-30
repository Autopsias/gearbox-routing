"""End-to-end CLI, bash shim, and documentation tests for Plan Board (SURF-03)."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import sys
import threading
import urllib.request

import pytest

from scripts.plan_board import cli, collect as cb

REPO_ROOT = Path(__file__).resolve().parents[2]
SHIM_PATH = REPO_ROOT / "scripts" / "plan-board"
DOC_PATH = REPO_ROOT / "docs" / "reference_plan_board.md"


def _git(repo: Path, *args: str) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update({
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    })
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert proc.returncode == 0, f"git {args} failed: {proc.stderr}"
    return proc.stdout.strip()


def _init_git_repo(repo: Path) -> Path:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    (repo / ".gitignore").write_text("_plans/\n", encoding="utf-8")
    (repo / "README.md").write_text("# fixture\n", encoding="utf-8")
    _git(repo, "add", ".gitignore", "README.md")
    _git(repo, "commit", "-m", "init")
    return repo


def _create_plan(
    repo: Path,
    slug: str,
    *,
    sessions: list[tuple[str, str]],
    hardened: bool = True,
    priority: str = "P1",
    touches: list[str] | None = None,
    with_worktree_claim: bool = False,
) -> Path:
    plan_dir = repo / "_plans" / slug
    plan_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "slug": slug,
        "title": f"Plan {slug}",
        "priority": priority,
        "created": "2026-11-30",
        "sessions": [{"id": sid} for sid, _ in sessions],
    }
    (plan_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    spec: dict[str, object] = {
        "slug": slug,
        "title": f"Plan {slug}",
        "priority": priority,
        "created": "2026-11-30",
        "items": [{"id": "i1", "touches": touches}] if touches else [],
    }
    if hardened:
        spec["hardening"] = {
            "timestamp": "2026-11-30T10:00:00Z",
            "mode": "quick",
            "blockers_remaining": 0,
            "recommend_exit_now": True,
            "spec_sha256": cb._hardening_banner().compute_spec_hash(spec),
        }
    (plan_dir / "spec.json").write_text(json.dumps(spec), encoding="utf-8")
    articles = "\n".join(
        f"<!-- ARTICLE:{sid}:BEGIN -->\n"
        f'<article id="{sid}" data-status="{st}" data-updated="2026-11-30">{sid}</article>\n'
        f"<!-- ARTICLE:{sid}:END -->"
        for sid, st in sessions
    )
    (plan_dir / "PLAN.html").write_text(f"<html><body>\n{articles}\n</body></html>\n", encoding="utf-8")
    if with_worktree_claim:
        (plan_dir / "_plan_worktree.json").write_text(
            json.dumps({"branch": f"plan/{slug}", "default_branch": "main"}),
            encoding="utf-8",
        )
    return plan_dir


def _run_shim(
    args: list[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(SHIM_PATH), *args],
        cwd=str(cwd or REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
        env=env,
        timeout=30,
    )


def _make_merged_plan_repo(root: Path, name: str, slug: str) -> Path:
    repo = _init_git_repo(root / name)
    _git(repo, "checkout", "-b", f"plan/{slug}")
    (repo / f"{slug}.txt").write_text("merged work\n", encoding="utf-8")
    _git(repo, "add", f"{slug}.txt")
    _git(repo, "commit", "-m", f"work for {slug}")
    _git(repo, "checkout", "main")
    _git(repo, "merge", "--ff-only", f"plan/{slug}")
    return _create_plan(repo, slug, sessions=[("s01", "DONE")], with_worktree_claim=True)


def _make_unmerged_plan_repo(root: Path, name: str, slug: str) -> Path:
    repo = _init_git_repo(root / name)
    _git(repo, "checkout", "-b", f"plan/{slug}")
    (repo / f"{slug}.txt").write_text("unmerged work\n", encoding="utf-8")
    _git(repo, "add", f"{slug}.txt")
    _git(repo, "commit", "-m", f"unmerged work for {slug}")
    _git(repo, "checkout", "main")
    return _create_plan(repo, slug, sessions=[("s01", "DONE")], with_worktree_claim=True)


def test_status_render_reconcile_end_to_end(tmp_path: Path) -> None:
    root = tmp_path / "ws"
    repo_a = _init_git_repo(root / "alpha")
    _create_plan(repo_a, "ready-plan", sessions=[("s01", "TODO")], touches=["src/a.py"])
    _make_merged_plan_repo(root, "beta", "zombie-plan")
    cache = tmp_path / "cache.json"
    out_html = tmp_path / "board.html"

    res_txt = _run_shim(["status", "--roots", str(root), "--cache-path", str(cache)], cwd=tmp_path)
    assert res_txt.returncode == 0, res_txt.stderr
    assert "Wave 1" in res_txt.stdout
    assert "alpha/ready-plan" in res_txt.stdout
    assert "beta/zombie-plan" in res_txt.stdout

    res_json = _run_shim(["--roots", str(root), "--cache-path", str(cache), "status", "--json"], cwd=tmp_path)
    assert res_json.returncode == 0, res_json.stderr
    snap = json.loads(res_json.stdout)
    assert {p["slug"] for p in snap["plans"]} == {"ready-plan", "zombie-plan"}
    assert len(snap["waves"]) == 1

    res_render = _run_shim(
        ["render", "--roots", str(root), "--cache-path", str(cache), "--output", str(out_html)],
        cwd=tmp_path,
    )
    assert res_render.returncode == 0, res_render.stderr
    html_text = out_html.read_text(encoding="utf-8")
    assert "Plan ready-plan" in html_text
    assert "Wave 1" in html_text

    res_rec = _run_shim(["reconcile", "--json", "--roots", str(root), "--cache-path", str(cache)], cwd=tmp_path)
    assert res_rec.returncode == 0, res_rec.stderr
    rec_data = json.loads(res_rec.stdout)
    assert len(rec_data) == 1
    only = next(iter(rec_data.values()))
    assert only["classification"] == "merged_zombie"
    assert only["integrated"] is True


def test_no_cache_does_not_touch_cache_file(tmp_path: Path) -> None:
    root = tmp_path / "ws"
    repo = _init_git_repo(root / "solo")
    _create_plan(repo, "solo-plan", sessions=[("s01", "TODO")])
    cache = tmp_path / "untouched-cache.json"

    res = _run_shim(["status", "--json", "--roots", str(root), "--cache-path", str(cache), "--no-cache"])
    assert res.returncode == 0, res.stderr
    assert not cache.exists()


def test_open_and_serve_subcommands(tmp_path: Path) -> None:
    root = tmp_path / "ws"
    repo = _init_git_repo(root / "alpha")
    _create_plan(repo, "open-plan", sessions=[("s01", "TODO")])
    cache = tmp_path / "cache.json"
    out_html = tmp_path / "out.html"

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    opened_log = tmp_path / "opened.txt"
    fake_open = fake_bin / "open"
    fake_open.write_text(f'#!/usr/bin/env bash\nprintf "%s\\n" "$1" > "{opened_log}"\n', encoding="utf-8")
    fake_open.chmod(fake_open.stat().st_mode | stat.S_IXUSR)

    env = dict(os.environ)
    env["PATH"] = f"{fake_bin}:{env.get('PATH', '')}"
    res_open = _run_shim(
        ["open", "--roots", str(root), "--cache-path", str(cache), "--output", str(out_html)],
        env=env,
    )
    assert res_open.returncode == 0, res_open.stderr
    assert out_html.is_file()
    assert opened_log.read_text(encoding="utf-8").strip() == str(out_html)

    proc = subprocess.Popen(
        [str(SHIM_PATH), "serve", "--port", "0", "--roots", str(root), "--cache-path", str(cache), "--output", str(out_html)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    killer = threading.Timer(30, proc.kill)  # also ends a wait for a first line that never comes
    killer.start()
    try:
        assert proc.stdout is not None
        line = proc.stdout.readline().strip()
        match = re.search(r"http://127\.0\.0\.1:\d+/", line)
        assert match is not None, f"unexpected serve startup output: {line!r}"
        with urllib.request.urlopen(match.group(0), timeout=5) as resp:
            assert resp.status == 200
            body = resp.read().decode("utf-8")
            assert "Plan open-plan" in body
    finally:
        # Not SIGINT: the session quality gate runs test files as background jobs of a shell, where SIGINT
        # is ignored. The server inherited that and stayed on (two were found).
        proc.terminate()
        proc.wait()
        killer.cancel()


def test_close_and_supersede_unique_slug_succeed(tmp_path: Path) -> None:
    root = tmp_path / "ws"
    plan_a = _make_merged_plan_repo(root, "repo-a", "close-me")
    plan_b = _make_merged_plan_repo(root, "repo-b", "replace-me")
    cache = tmp_path / "cache.json"

    res_close = _run_shim(
        ["close", "close-me", "--note", "Merged cleanly", "--roots", str(root), "--cache-path", str(cache)],
    )
    assert res_close.returncode == 0, res_close.stderr
    assert (plan_a / "CLOSEOUT.md").is_file()
    assert "untracked" in res_close.stdout.lower()

    res_sup = _run_shim(
        [
            "supersede",
            "replace-me",
            "--by",
            "new-plan-v2",
            "--reason",
            "Replaced by v2",
            "--roots",
            str(root),
            "--cache-path",
            str(cache),
        ],
    )
    assert res_sup.returncode == 0, res_sup.stderr
    assert (plan_b / "SUPERSEDED.md").is_file()
    assert "new-plan-v2" in (plan_b / "SUPERSEDED.md").read_text(encoding="utf-8")


def test_close_refusal_exits_nonzero(tmp_path: Path) -> None:
    root = tmp_path / "ws"
    plan_dir = _make_unmerged_plan_repo(root, "repo-unmerged", "unmerged-plan")
    cache = tmp_path / "cache.json"
    manifest_before = (plan_dir / "manifest.json").read_bytes()

    res = _run_shim(
        ["close", "unmerged-plan", "--note", "Attempt close", "--roots", str(root), "--cache-path", str(cache)],
    )
    assert res.returncode != 0
    assert "refused" in res.stderr.lower()
    assert "--force" in res.stderr
    assert not (plan_dir / "CLOSEOUT.md").exists()
    assert (plan_dir / "manifest.json").read_bytes() == manifest_before


def test_ambiguous_slug_refuses_mutation(tmp_path: Path) -> None:
    root = tmp_path / "ws"
    plan_a = _make_merged_plan_repo(root, "repo-one", "shared-slug")
    plan_b = _make_merged_plan_repo(root, "repo-two", "shared-slug")
    canon_a = os.path.realpath(plan_a)
    canon_b = os.path.realpath(plan_b)
    cache = tmp_path / "cache.json"

    res_close = _run_shim(
        ["close", "shared-slug", "--note", "dup", "--force", "--roots", str(root), "--cache-path", str(cache)],
    )
    assert res_close.returncode != 0
    assert canon_a in res_close.stderr
    assert canon_b in res_close.stderr
    assert not (plan_a / "CLOSEOUT.md").exists()
    assert not (plan_b / "CLOSEOUT.md").exists()

    res_sup = _run_shim(
        [
            "supersede",
            "shared-slug",
            "--by",
            "replacement",
            "--reason",
            "dup",
            "--force",
            "--roots",
            str(root),
            "--cache-path",
            str(cache),
        ],
    )
    assert res_sup.returncode != 0
    assert canon_a in res_sup.stderr
    assert canon_b in res_sup.stderr
    assert not (plan_a / "SUPERSEDED.md").exists()
    assert not (plan_b / "SUPERSEDED.md").exists()

    res_explicit = _run_shim(
        ["close", canon_a, "--note", "explicit", "--roots", str(root), "--cache-path", str(cache)],
    )
    assert res_explicit.returncode == 0, res_explicit.stderr
    assert (plan_a / "CLOSEOUT.md").is_file()
    assert not (plan_b / "CLOSEOUT.md").exists()


@pytest.mark.parametrize("fallback_name", ["python3.12", "python3.11"])
def test_shim_falls_back_to_supported_versioned_python(tmp_path: Path, fallback_name: str) -> None:
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    bad_py3 = fake_bin / "python3"
    bad_py3.write_text("#!/usr/bin/env bash\nexit 1\n", encoding="utf-8")
    bad_py3.chmod(bad_py3.stat().st_mode | stat.S_IXUSR)

    good_py = fake_bin / fallback_name
    good_py.symlink_to(sys.executable)

    empty_root = tmp_path / "empty-ws"
    empty_root.mkdir()
    cache = tmp_path / "cache.json"
    env = {
        "PATH": f"{fake_bin}:/usr/bin:/bin",
        "HOME": str(tmp_path),
    }
    res = _run_shim(["status", "--json", "--roots", str(empty_root), "--cache-path", str(cache)], env=env)
    assert res.returncode == 0, res.stderr
    payload = json.loads(res.stdout)
    assert payload["plans"] == []


def test_shim_errors_cleanly_when_no_supported_python(tmp_path: Path) -> None:
    fake_bin = tmp_path / "no-py-bin"
    fake_bin.mkdir()
    for name in ("python3", "python3.14", "python3.13", "python3.12", "python3.11"):
        stub = fake_bin / name
        stub.write_text("#!/usr/bin/env bash\nexit 1\n", encoding="utf-8")
        stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
    env = {"PATH": f"{fake_bin}:/usr/bin:/bin", "HOME": str(tmp_path)}
    res = _run_shim(["status"], env=env)
    assert res.returncode != 0
    assert "3.11" in res.stderr


def _extract_doc_invocations(doc_text: str) -> list[list[str]]:
    invocations: list[list[str]] = []
    in_fence = False
    for raw_line in doc_text.splitlines():
        stripped = raw_line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        candidates: list[str] = [stripped] if in_fence else re.findall(r"`([^`\n]+)`", raw_line)
        for cand in candidates:
            s = cand.strip()
            if s.startswith(("scripts/plan-board ", "~/.claude/scripts/plan-board ")):
                tokens = shlex.split(s)[1:]
                if tokens:
                    invocations.append(tokens)
    return invocations


def _parser_option_sets(parser: argparse.ArgumentParser) -> tuple[set[str], dict[str, set[str]]]:
    global_opts: set[str] = set()
    sub_opts: dict[str, set[str]] = {}
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for name, sp in action.choices.items():
                sub_opts[name] = {opt for act in sp._actions for opt in act.option_strings}
        else:
            global_opts.update(action.option_strings)
    return global_opts, sub_opts


def test_documented_cli_flags_by_command() -> None:
    doc_text = DOC_PATH.read_text(encoding="utf-8")
    invocations = _extract_doc_invocations(doc_text)
    assert invocations, "no plan-board invocations found in docs/reference_plan_board.md"

    parser = cli.build_parser()
    global_opts, sub_opts = _parser_option_sets(parser)
    subcommands = set(sub_opts)
    help_cache: dict[str, str] = {}

    for tokens in invocations:
        selected = next((t for t in tokens if t in subcommands), None)
        assert selected is not None, f"documented invocation missing valid subcommand: {tokens}"
        allowed = global_opts | sub_opts[selected]
        if selected not in help_cache:
            hp = _run_shim([selected, "--help"])
            assert hp.returncode == 0, hp.stderr
            help_cache[selected] = hp.stdout

        flags_used = [t.split("=", 1)[0] for t in tokens if t.startswith("-")]
        for flag in flags_used:
            assert flag in allowed, f"flag {flag!r} not valid for subcommand {selected!r} in {tokens}"
            assert flag in help_cache[selected], f"flag {flag!r} missing from `plan-board {selected} --help`"

        concrete = [
            "dummy-val" if (t.startswith("<") and t.endswith(">")) else t
            for t in tokens
        ]
        parsed = parser.parse_args(concrete)
        assert parsed.command == selected


def test_close_squash_merged_plan_with_nearby_main_edit(tmp_path: Path) -> None:
    from scripts.plan_board._git_ops import (
        _first_parent_commit_files,
        commit_tree,
        git_cherry,
        merge_base,
        rev_parse_tree,
        verify_tip_integrated,
    )

    root = tmp_path / "ws"
    repo = _init_git_repo(root / "repo-sq")
    lines = [f"line-{i}" for i in range(1, 11)]
    (repo / "f.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    _git(repo, "add", "f.txt")
    _git(repo, "commit", "-m", "seed multiline f.txt")

    _git(repo, "checkout", "-b", "plan/sq-nearby")
    p_lines = list(lines)
    p_lines[8] = "plan-edit-line-9"
    (repo / "f.txt").write_text("\n".join(p_lines) + "\n", encoding="utf-8")
    (repo / "trail ").write_text("trailing space file\n", encoding="utf-8")
    _git(repo, "add", "f.txt", "trail ")
    _git(repo, "commit", "-m", "plan commit 1")
    p_lines[9] = "plan-edit-line-10"
    (repo / "f.txt").write_text("\n".join(p_lines) + "\n", encoding="utf-8")
    _git(repo, "commit", "-am", "plan commit 2")
    tip_sha = _git(repo, "rev-parse", "HEAD")

    _git(repo, "checkout", "main")
    m_lines = list(lines)
    m_lines[6] = "main-nearby-line-7"
    (repo / "f.txt").write_text("\n".join(m_lines) + "\n", encoding="utf-8")
    _git(repo, "commit", "-am", "nearby edit on main")

    _git(repo, "merge", "--squash", "plan/sq-nearby")
    _git(repo, "commit", "-m", "squash merge plan/sq-nearby")
    base_sha = _git(repo, "rev-parse", "HEAD")
    base_tree = rev_parse_tree(repo, base_sha)
    assert base_tree is not None

    mb = merge_base(repo, base_sha, tip_sha)
    tip_tree = rev_parse_tree(repo, tip_sha)
    assert mb is not None and tip_tree is not None
    syn = commit_tree(repo, tip_tree, [mb], "probe")
    assert syn is not None
    assert any(sign == "+" for sign, _ in (git_cherry(repo, base_sha, syn) or []))
    assert any(sign == "+" for sign, _ in (git_cherry(repo, base_sha, tip_sha) or []))

    fp_files = _first_parent_commit_files(repo, mb, base_sha)
    assert fp_files is not None
    by_sha = dict(fp_files)
    assert by_sha[base_sha] == {"f.txt", "trail "}
    assert all("\n" not in fn and "\r" not in fn for _, fset in fp_files for fn in fset)

    assert verify_tip_integrated(repo, base_sha, base_tree, tip_sha, []) == (True, False, "squash_replay")

    plan_dir = _create_plan(repo, "sq-nearby", sessions=[("s01", "DONE")], with_worktree_claim=True)
    cache = tmp_path / "cache.json"
    res = _run_shim(["close", "sq-nearby", "--roots", str(root), "--cache-path", str(cache)])
    assert res.returncode == 0, res.stderr
    assert (plan_dir / "CLOSEOUT.md").is_file()


def _with_generated_at(raw_json: str, ts: str) -> str:
    return re.sub(r'\n  "generated_at": "[^"]+"', f'\n  "generated_at": "{ts}"', raw_json, count=1)


def _setup_fast_path_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, Path, Path, Path, dict[str, str]]:
    from scripts.plan_board import discover

    home = tmp_path / "home"
    cfg_path = home / ".gearbox-state" / "plan-board" / "config.json"
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(json.dumps({"repo_aliases": {"beta-alias": "beta"}}), encoding="utf-8")
    monkeypatch.setattr(discover, "DEFAULT_CONFIG_PATH", cfg_path)
    shim_env = {**os.environ, "HOME": str(home)}

    root = tmp_path / "ws"
    repo_a = _init_git_repo(root / "alpha")
    repo_b = _init_git_repo(root / "beta")
    p_one = _create_plan(repo_a, "p-one", sessions=[("s01", "TODO")], touches=["src/a.py"])
    spec_one = json.loads((p_one / "spec.json").read_text(encoding="utf-8"))
    spec_one.pop("hardening", None)
    spec_one["target_repos"] = ["beta-alias"]
    spec_one["hardening"] = {
        "timestamp": "2026-11-30T10:00:00Z", "mode": "quick", "blockers_remaining": 0,
        "recommend_exit_now": True, "spec_sha256": cb._hardening_banner().compute_spec_hash(spec_one),
    }
    (p_one / "spec.json").write_text(json.dumps(spec_one), encoding="utf-8")
    p_two = _create_plan(repo_a, "p-two", sessions=[("s01", "TODO")], touches=["src/two.py"])
    _create_plan(repo_b, "p-beta", sessions=[("s01", "TODO")], priority="P2", touches=["src/b.py"])
    return root, repo_b, p_one, p_two, cfg_path, shim_env


def test_warm_status_json_fast_path_parity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import io
    from scripts.plan_board._io_cache import fast_cache_path, fast_meta_cache_path, fast_scheduled_cache_path
    from scripts.plan_board.model import to_deterministic_json
    from scripts.plan_board.waves import compute_schedule

    root, _, _, _, cfg_path, shim_env = _setup_fast_path_fixture(tmp_path, monkeypatch)
    cache = tmp_path / "cache.json"

    cold = _run_shim(["status", "--json", "--roots", str(root), "--cache-path", str(cache)], env=shim_env)
    assert cold.returncode == 0, cold.stderr
    meta_file = fast_meta_cache_path(cache)
    sched_file = fast_scheduled_cache_path(cache)
    snap_file = fast_cache_path(cache)
    assert meta_file.is_file() and sched_file.is_file() and snap_file.is_file()
    assert meta_file.stat().st_size < 256 * 1024
    meta_obj = json.loads(meta_file.read_text(encoding="utf-8"))
    assert meta_obj["schema_version"] == 4
    assert "snapshot" not in meta_obj and "scheduled_json" not in meta_obj

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(cli, "collect_board", lambda **_kw: (_ for _ in ()).throw(AssertionError("slow path hit")))
        buf = io.StringIO()
        mp.setattr(sys, "stdout", buf)
        assert cli.main(["--roots=" + str(root), "status", "--json", f"--cache-path={cache}"]) == 0

    warm_shim = _run_shim(["status", "--json", "--roots", str(root), "--cache-path", str(cache)], env=shim_env)
    assert warm_shim.returncode == 0, warm_shim.stderr

    fresh_snap = cb.collect_board([str(root)], config_path=cfg_path, cache_path=tmp_path / "fresh.json")
    expected = to_deterministic_json(compute_schedule(fresh_snap, config_path=cfg_path).snapshot)
    assert _with_generated_at(cold.stdout, fresh_snap.generated_at) == expected
    assert _with_generated_at(buf.getvalue(), fresh_snap.generated_at) == expected
    assert _with_generated_at(warm_shim.stdout, fresh_snap.generated_at) == expected


def test_warm_cli_direct_and_module_entry_stay_lean(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root, _, _, _, _, shim_env = _setup_fast_path_fixture(tmp_path, monkeypatch)
    cache = tmp_path / "cache.json"
    cold = _run_shim(["status", "--json", "--roots", str(root), "--cache-path", str(cache)], env=shim_env)
    assert cold.returncode == 0, cold.stderr

    mod_env = {**shim_env, "PYTHONPATH": str(REPO_ROOT)}
    via_m = subprocess.run(
        [sys.executable, "-S", "-m", "scripts.plan_board.cli", "status", "--json", "--roots", str(root), "--cache-path", str(cache)],
        capture_output=True, text=True, check=False, env=mod_env, timeout=30,
    )
    assert via_m.returncode == 0, via_m.stderr
    assert _with_generated_at(via_m.stdout, "TS") == _with_generated_at(cold.stdout, "TS")

    probe = (
        "import io, sys\n"
        f"sys.path.insert(0, {str(REPO_ROOT / 'scripts/plan_board')!r})\n"
        "import cli\n"
        "buf = io.BytesIO()\n"
        "class _Out:\n"
        "    buffer = buf\n"
        "    def flush(self): pass\n"
        "sys.stdout = _Out()\n"
        f"rc = cli.main(['--roots={root}', 'status', '--json', '--cache-path={cache}'])\n"
        "assert rc == 0\n"
        "heavy = {'argparse','pathlib','dataclasses','datetime','tempfile','contextlib','runpy',"
        "'scripts.plan_board','scripts.plan_board.collect','scripts.plan_board.model','scripts.plan_board.waves'}\n"
        "leaked = sorted(heavy & set(sys.modules))\n"
        "assert not leaked, f'heavy modules imported on warm fast path: {leaked}'\n"
        "assert len(buf.getvalue()) > 20\n"
    )
    lean = subprocess.run([sys.executable, "-S", "-c", probe], capture_output=True, text=True, check=False, env=shim_env, timeout=30)
    assert lean.returncode == 0, lean.stderr
    direct = subprocess.run(
        [sys.executable, "-S", str(REPO_ROOT / "scripts/plan_board/cli.py"), "status", "--json", "--roots", str(root), "--cache-path", str(cache)],
        capture_output=True, text=True, check=False, env=mod_env, timeout=30,
    )
    assert direct.returncode == 0, direct.stderr
    assert _with_generated_at(direct.stdout, "TS") == _with_generated_at(cold.stdout, "TS")


def test_warm_status_json_fast_path_invalidations(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from datetime import datetime, timedelta, timezone
    import socket
    import uuid
    from scripts.plan_board._io_cache import (
        fast_cache_path,
        fast_meta_cache_path,
        fast_scheduled_cache_path,
        remove_fast_board_snapshot,
        try_fast_scheduled_json,
    )

    root, repo_b, p_one, p_two, cfg_path, shim_env = _setup_fast_path_fixture(tmp_path, monkeypatch)
    cache = tmp_path / "cache.json"
    assert _run_shim(["status", "--json", "--roots", str(root), "--cache-path", str(cache)], env=shim_env).returncode == 0

    cfg_path.write_text(json.dumps({"repo_aliases": {}}), encoding="utf-8")
    after_cfg = json.loads(_run_shim(["status", "--json", "--roots", str(root), "--cache-path", str(cache)], env=shim_env).stdout)
    assert any("unknown_target_repo" in d for d in after_cfg["diagnostics"])

    (p_one / "PLAN.html").write_text(
        '<!-- ARTICLE:s01:BEGIN -->\n<article id="s01" data-status="DONE">s01</article>\n<!-- ARTICLE:s01:END -->\n',
        encoding="utf-8",
    )
    after_sidecar = json.loads(_run_shim(["status", "--json", "--roots", str(root), "--cache-path", str(cache)], env=shim_env).stdout)
    assert {p["slug"]: p["lifecycle_state"] for p in after_sidecar["plans"]}["p-one"] == "closed"

    _create_plan(repo_b, "p-added", sessions=[("s01", "TODO")], touches=["src/new.py"])
    after_dir = json.loads(_run_shim(["status", "--json", "--roots", str(root), "--cache-path", str(cache)], env=shim_env).stdout)
    assert "p-added" in {p["slug"] for p in after_dir["plans"]}

    sched_file = fast_scheduled_cache_path(cache)
    sched_file.unlink()
    after_missing_sched = _run_shim(["status", "--json", "--roots", str(root), "--cache-path", str(cache)], env=shim_env)
    assert after_missing_sched.returncode == 0, after_missing_sched.stderr
    assert sched_file.is_file()
    assert "p-added" in {p["slug"] for p in json.loads(after_missing_sched.stdout)["plans"]}

    t0 = datetime.now(timezone.utc) - timedelta(seconds=3590)
    (p_two / ".lock").write_text(
        json.dumps({"pid": os.getpid(), "started_at": t0.isoformat(), "host": socket.gethostname(), "machine_id": uuid.getnode()}),
        encoding="utf-8",
    )
    cb.collect_board([str(root)], config_path=cfg_path, cache_path=cache, now=t0 + timedelta(seconds=60))
    roots_key = [os.path.realpath(root)]
    hit_live = try_fast_scheduled_json(cache, roots_key, cfg_path, now=t0 + timedelta(seconds=120))
    assert hit_live is not None
    assert {p["slug"]: p["lifecycle_state"] for p in json.loads(hit_live)["plans"]}["p-two"] == "in_flight"
    assert try_fast_scheduled_json(cache, roots_key, cfg_path, now=t0 + timedelta(seconds=3605)) is None

    remove_fast_board_snapshot(cache)
    assert not fast_meta_cache_path(cache).exists()
    assert not sched_file.exists()
    assert not fast_cache_path(cache).exists()
