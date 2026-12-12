"""Tests for SH-03 (commit-hook autofix retry) and SH-04 (dirty-worktree hygiene & quarantine)."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import auto_hygiene as ah
import auto_policy as ap
import plan_ship as pship
import plan_worktree as pwt
import run_state_io as rsi
import worktree as wt

SLUG = "hygiene-test-plan"


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _install_hook(repo_root: Path, script: str) -> None:
    rc, gdir, _ = wt.git(["rev-parse", "--git-common-dir"], repo_root)
    assert rc == 0
    common = Path(gdir) if Path(gdir).is_absolute() else (repo_root / gdir)
    hook = common / "hooks" / "pre-commit"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text(script, encoding="utf-8")
    hook.chmod(0o755)


def _init_repo(tmp_path: Path, *, ignore_plans: bool = False) -> dict[str, Path]:
    root = tmp_path / "repo"
    root.mkdir(parents=True)
    wt.git(["init", "-q", "-b", "main"], root, check=True)
    wt.git(["config", "user.email", "test@example.com"], root, check=True)
    wt.git(["config", "user.name", "Test User"], root, check=True)
    if ignore_plans:
        (root / ".gitignore").write_text("_plans/\n", encoding="utf-8")
    (root / "src").mkdir()
    (root / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    (root / "src" / "other.py").write_text("y = 1\n", encoding="utf-8")
    wt.git(["add", "-A"], root, check=True)
    wt.git(["commit", "-q", "-m", "initial"], root, check=True)

    plan_dir = root / "_plans" / SLUG
    plan_dir.mkdir(parents=True)
    (plan_dir / "manifest.json").write_text(
        json.dumps({"slug": SLUG, "sessions": [{"id": "s03"}]}), encoding="utf-8",
    )
    return {"root": root, "plan_dir": plan_dir}


def _read_events(plan_dir: Path) -> list[dict]:
    ndjson = plan_dir / "run.ndjson"
    if not ndjson.exists():
        return []
    return [json.loads(line) for line in ndjson.read_text(encoding="utf-8").splitlines() if line.strip()]


def _decisions(plan_dir: Path, sid: str) -> list[Path]:
    d = plan_dir / "_decisions"
    return sorted(d.glob(f"{sid}.auto-*.md")) if d.is_dir() else []


def _non_plans_status(root: Path) -> list[str]:
    lines = wt.git(["status", "--porcelain"], root, strip=False)[1].splitlines()
    return [ln for ln in lines if ln.strip() and not ln[3:].startswith("_plans/")]


def _stage_file(root: Path, rel: str, content: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    wt.git(["add", rel], root, check=True)
    return path


def _commit_on(root: Path, branch: str, files: dict[str, str], msg: str, *, create: bool = False) -> None:
    wt.git(["checkout", "-q", *(["-b"] if create else []), branch], root, check=True)
    for rel, content in files.items():
        _stage_file(root, rel, content)
    wt.git(["commit", "-q", "-m", msg], root, check=True)


def test_git_step_passes_session_and_executes_autofix_via_shipping_cli(tmp_path: Path) -> None:
    fx = _init_repo(tmp_path)
    root, plan_dir = fx["root"], fx["plan_dir"]
    ap.set_auto_mode(plan_dir, True)
    state = pwt.ensure_plan_worktree(plan_dir, project_root=root)
    tree = Path(state["path"])

    step = pship.git_step(plan_dir, "commit", "git:repo", "s03")
    assert step["kind"] == "argv"
    assert "--session" in step["argv"]
    assert step["argv"][step["argv"].index("--session") + 1] == "s03"

    (tree / "src" / "app.py").write_text("x=2\n", encoding="utf-8")
    _install_hook(
        root,
        "#!/bin/sh\n"
        'if grep -q "x=2" src/app.py; then\n'
        '  printf "x = 2\\n" > src/app.py\n'
        '  echo "ruff format: reformatted src/app.py" >&2\n'
        "  exit 1\n"
        "fi\n"
        "exit 0\n",
    )

    proc = subprocess.run(
        step["argv"], cwd=step["cwd"], capture_output=True, text=True, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["status"] == "committed"
    assert payload["files"] == ["src/app.py"]
    assert (tree / "src" / "app.py").read_text(encoding="utf-8") == "x = 2\n"
    assert len(_decisions(plan_dir, "s03")) == 1
    events = _read_events(plan_dir)
    assert any(e["event"] == "commit_hook_autofix_retry" and e["session_ids"] == ["s03"] for e in events)
    assert ap.get_auto_action_counts(plan_dir, "s03")["session_auto_actions"] == 1


def test_ruff_autofix_retry_isolates_prestaged_plans_and_scratch_with_gitignored_plans(
    tmp_path: Path,
) -> None:
    fx = _init_repo(tmp_path, ignore_plans=True)
    root, plan_dir = fx["root"], fx["plan_dir"]
    ap.set_auto_mode(plan_dir, True)

    (root / "_plans" / "sibling.txt").write_text("sibling plan state\n", encoding="utf-8")
    wt.git(["add", "-f", "_plans/sibling.txt"], root, check=True)
    (root / "src" / "app.py").write_text("x=9\n", encoding="utf-8")
    wt.git(["add", "src/app.py"], root, check=True)
    (root / "scratch.tmp").write_text("do not stage me\n", encoding="utf-8")

    _install_hook(
        root,
        "#!/bin/sh\n"
        'if grep -q "x=9" src/app.py; then\n'
        '  printf "x = 9\\n" > src/app.py\n'
        '  echo "ruff check --fix: fixed 1 file" >&2\n'
        "  exit 1\n"
        "fi\n"
        "exit 0\n",
    )

    rc, out, err = ah.safe_commit_with_autofix_retry(
        root, ["commit", "-m", "feat: update app"], plan_dir, "s03", auto_mode=True, slug=SLUG,
    )
    assert rc == 0, (out, err)

    _, committed, _ = wt.git(["show", "--name-only", "--format=", "HEAD"], root, check=True)
    assert committed.splitlines() == ["src/app.py"]

    _, still_staged, _ = wt.git(["diff", "--cached", "--name-only"], root, check=True)
    assert still_staged.splitlines() == ["_plans/sibling.txt"]

    _, porcelain, _ = wt.git(["status", "--porcelain"], root, strip=False, check=True)
    assert "?? scratch.tmp" in porcelain.splitlines()
    assert len(_decisions(plan_dir, "s03")) == 1
    assert any(e["event"] == "commit_hook_autofix_retry" for e in _read_events(plan_dir))


def test_legacy_non_auto_preserves_generating_hook_while_auto_refuses_unknown(tmp_path: Path) -> None:
    fx = _init_repo(tmp_path)
    root, plan_dir = fx["root"], fx["plan_dir"]
    _install_hook(
        root,
        "#!/bin/sh\n"
        "f=src/generated.txt\n"
        '[ -f "$f" ] && exit 0\n'
        'echo GENERATED > "$f"\n'
        'echo "custom-generator wrote file" >&2\n'
        "exit 1\n",
    )

    (root / "src" / "app.py").write_text("x = 2\n", encoding="utf-8")
    wt.git(["add", "src/app.py"], root, check=True)
    rc_auto, _, _ = ah.safe_commit_with_autofix_retry(
        root, ["commit", "-m", "auto"], plan_dir, "s03", auto_mode=True, slug=SLUG,
    )
    assert rc_auto != 0
    assert not _decisions(plan_dir, "s03")
    assert ap.get_auto_action_counts(plan_dir, "s03")["session_auto_actions"] == 0

    (root / "src" / "generated.txt").unlink()
    rc_legacy, _, _ = ah.safe_commit_with_autofix_retry(
        root, ["commit", "-m", "legacy"], plan_dir, "s03", auto_mode=False, slug=SLUG,
    )
    assert rc_legacy == 0
    _, committed, _ = wt.git(["show", "--name-only", "--format=", "HEAD"], root, check=True)
    assert "src/generated.txt" in committed.splitlines()


@pytest.mark.parametrize(
    "hook_stdout",
    [
        "gitleaks: detected AWS secret in src/app.py",
        "check_file_sizes: src/app.py exceeds 500 LOC",
        "verify-routing failed on model-routing.yaml",
        "ruff ran but secret detected by bandit",
    ],
)
def test_stdout_only_security_or_ratchet_hook_refuses_without_retry(
    tmp_path: Path, hook_stdout: str,
) -> None:
    fx = _init_repo(tmp_path)
    root, plan_dir = fx["root"], fx["plan_dir"]
    (root / "src" / "app.py").write_text("x=3\n", encoding="utf-8")
    wt.git(["add", "src/app.py"], root, check=True)
    _install_hook(
        root,
        "#!/bin/sh\n"
        'printf "x = 3\\n" > src/app.py\n'
        f'printf "%s\\n" "{hook_stdout}"\n'
        "exit 1\n",
    )

    rc, out, err = ah.safe_commit_with_autofix_retry(
        root, ["commit", "-m", "blocked"], plan_dir, "s03", auto_mode=True, slug=SLUG,
    )
    assert rc != 0
    assert hook_stdout in f"{out}\n{err}"
    assert not _decisions(plan_dir, "s03")
    assert ap.get_auto_action_counts(plan_dir, "s03")["session_auto_actions"] == 0


def test_no_verify_flag_is_refused(tmp_path: Path) -> None:
    fx = _init_repo(tmp_path)
    rc, _, err = ah.safe_commit_with_autofix_retry(
        fx["root"], ["commit", "--no-verify", "-m", "skip"], fx["plan_dir"], "s03", auto_mode=True,
    )
    assert rc != 0 and "--no-verify" in err


def test_budget_exhaustion_leaves_index_worktree_and_quarantine_untouched(tmp_path: Path) -> None:
    fx = _init_repo(tmp_path)
    root, plan_dir = fx["root"], fx["plan_dir"]
    state = rsi._default_state()
    state["auto_actions"] = {"plan": 8, "sessions": {"s03": 8}}
    rsi.save_state(plan_dir, state)

    (root / "src" / "app.py").write_text("x = 10\n", encoding="utf-8")
    (root / "scratch.log").write_text("keep me\n", encoding="utf-8")
    git_dir = root / ".git"
    res = ah.clean_worktree_for_auto_land(root, plan_dir, ["src/app.py"], git_dir, session_id="s03")
    assert res["status"] == "budget_exhausted"
    assert res["rail"] == ap.RAIL_CIRCUIT_BREAKER
    assert (root / "scratch.log").read_text(encoding="utf-8") == "keep me\n"
    assert wt.git(["diff", "--cached", "--name-only"], root)[1] == ""
    assert not (git_dir / ah.QUARANTINE_DIR).exists()


def test_clean_worktree_commits_declared_touches_with_decision_and_event(tmp_path: Path) -> None:
    fx = _init_repo(tmp_path)
    root, plan_dir = fx["root"], fx["plan_dir"]
    (root / "src" / "app.py").write_text("x = 42\n", encoding="utf-8")
    res = ah.clean_worktree_for_auto_land(root, plan_dir, ["src/app.py"], root / ".git", session_id="s03")
    assert res["status"] == "cleaned" and res["committed"] == ["src/app.py"] and res["quarantined"] == []
    assert res["commit_sha"] and _non_plans_status(root) == []
    assert len(_decisions(plan_dir, "s03")) == 1
    assert any(e["event"] == "worktree_auto_hygiene" for e in _read_events(plan_dir))


def test_clean_worktree_quarantines_untracked_scratch_with_verified_sha256(tmp_path: Path) -> None:
    fx = _init_repo(tmp_path)
    root, plan_dir = fx["root"], fx["plan_dir"]
    payload = b"temporary debug output\n"
    (root / "tmp_notes.txt").write_bytes(payload)

    res = ah.clean_worktree_for_auto_land(root, plan_dir, ["src/app.py"], root / ".git", session_id="s03")
    assert res["status"] == "cleaned" and not (root / "tmp_notes.txt").exists() and len(res["quarantined"]) == 1
    entry = res["quarantined"][0]
    assert entry["path"] == "tmp_notes.txt" and entry["sha256"] == _sha256(payload)
    assert Path(entry["quarantine"]).read_bytes() == payload
    sidecar = json.loads(Path(res["sidecar"]).read_text(encoding="utf-8"))
    assert sidecar["files"][0]["sha256"] == _sha256(payload)
    assert any(e["event"] == "worktree_auto_hygiene" for e in _read_events(plan_dir))


@pytest.mark.parametrize("secret_name", [".env", "certs/prod.key"])
def test_clean_worktree_refuses_secret_files_fail_closed(tmp_path: Path, secret_name: str) -> None:
    fx = _init_repo(tmp_path)
    root, plan_dir = fx["root"], fx["plan_dir"]
    target = root / secret_name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("SECRET=123\n", encoding="utf-8")

    res = ah.clean_worktree_for_auto_land(root, plan_dir, ["src/app.py"], root / ".git", session_id="s03")
    assert res["status"] == "refused" and res["rail"] == ap.RAIL_SECURITY_EGRESS_WAIVER
    assert target.exists() and not (root / ".git" / ah.QUARANTINE_DIR).exists()
    assert ap.get_auto_action_counts(plan_dir, "s03")["session_auto_actions"] == 0


def test_clean_worktree_refuses_sensitive_paths_fail_closed(tmp_path: Path) -> None:
    fx = _init_repo(tmp_path)
    root, plan_dir = fx["root"], fx["plan_dir"]
    (root / "hooks").mkdir()
    (root / "hooks" / "guard.py").write_text("# sensitive\n", encoding="utf-8")

    res = ah.clean_worktree_for_auto_land(root, plan_dir, ["hooks/guard.py"], root / ".git", session_id="s03")
    assert res["status"] == "refused" and res["rail"] == ap.RAIL_SECURITY_EGRESS_WAIVER
    assert (root / "hooks" / "guard.py").exists() and not (root / ".git" / ah.QUARANTINE_DIR).exists()


def test_clean_worktree_refuses_out_of_scope_tracked_edit(tmp_path: Path) -> None:
    fx = _init_repo(tmp_path)
    root, plan_dir = fx["root"], fx["plan_dir"]
    (root / "src" / "other.py").write_text("y = 999\n", encoding="utf-8")

    res = ah.clean_worktree_for_auto_land(root, plan_dir, ["src/app.py"], root / ".git", session_id="s03")
    assert res["status"] == "refused" and res["rail"] == ap.RAIL_HUMAN_ONLY_OR_SCOPE_CUT
    assert res["refused"] == ["src/other.py"]
    assert (root / "src" / "other.py").read_text(encoding="utf-8") == "y = 999\n"


def test_quarantine_blocked_session_staged_only(tmp_path: Path) -> None:
    fx = _init_repo(tmp_path)
    root, plan_dir = fx["root"], fx["plan_dir"]
    (root / "src" / "app.py").write_text("x = 100\n", encoding="utf-8")
    wt.git(["add", "src/app.py"], root, check=True)

    res = ah.quarantine_blocked_session_edits(plan_dir, "s03", root)
    assert res["status"] == "quarantined"
    assert res["staged_patch"]["present"] is True
    assert res["unstaged_patch"]["present"] is False
    patch_bytes = Path(res["staged_patch"]["path"]).read_bytes()
    assert _sha256(patch_bytes) == res["staged_patch"]["sha256"]
    assert b"x = 100" in patch_bytes
    assert _non_plans_status(root) == []
    assert wt.git(["diff", "--cached", "--name-only"], root)[1] == ""
    assert (root / "src" / "app.py").read_text(encoding="utf-8") == "x = 1\n"


def test_quarantine_blocked_session_unstaged_only(tmp_path: Path) -> None:
    fx = _init_repo(tmp_path)
    root, plan_dir = fx["root"], fx["plan_dir"]
    (root / "src" / "app.py").write_text("x = 200\n", encoding="utf-8")

    res = ah.quarantine_blocked_session_edits(plan_dir, "s03", root)
    assert res["status"] == "quarantined"
    assert res["staged_patch"]["present"] is False
    assert res["unstaged_patch"]["present"] is True
    patch_bytes = Path(res["unstaged_patch"]["path"]).read_bytes()
    assert _sha256(patch_bytes) == res["unstaged_patch"]["sha256"]
    assert b"x = 200" in patch_bytes
    assert _non_plans_status(root) == []
    assert wt.git(["diff", "--cached", "--name-only"], root)[1] == ""
    assert (root / "src" / "app.py").read_text(encoding="utf-8") == "x = 1\n"


def test_quarantine_blocked_session_mixed_edits_and_scratch(tmp_path: Path) -> None:
    fx = _init_repo(tmp_path)
    root, plan_dir = fx["root"], fx["plan_dir"]
    (root / "src" / "app.py").write_text("x = 300\n", encoding="utf-8")
    wt.git(["add", "src/app.py"], root, check=True)
    (root / "src" / "app.py").write_text("x = 301\n", encoding="utf-8")
    (root / "src" / "brand_new.py").write_text("z = 1\n", encoding="utf-8")
    wt.git(["add", "src/brand_new.py"], root, check=True)
    scratch = b"scratch payload\n"
    (root / "debug.out").write_bytes(scratch)

    res = ah.quarantine_blocked_session_edits(plan_dir, "s03", root)
    assert res["status"] == "quarantined"
    assert res["staged_patch"]["present"] is True
    assert res["unstaged_patch"]["present"] is True
    staged_bytes = Path(res["staged_patch"]["path"]).read_bytes()
    unstaged_bytes = Path(res["unstaged_patch"]["path"]).read_bytes()
    assert _sha256(staged_bytes) == res["staged_patch"]["sha256"]
    assert _sha256(unstaged_bytes) == res["unstaged_patch"]["sha256"]
    assert b"x = 300" in staged_bytes and b"brand_new.py" in staged_bytes
    assert b"x = 301" in unstaged_bytes
    assert len(res["quarantined"]) == 1
    assert Path(res["quarantined"][0]["quarantine"]).read_bytes() == scratch
    assert _non_plans_status(root) == []
    assert wt.git(["diff", "--cached", "--name-only"], root)[1] == ""
    assert not (root / "src" / "brand_new.py").exists()
    assert not (root / "debug.out").exists()
    assert len(_decisions(plan_dir, "s03")) == 1
    assert any(e["event"] == "blocked_session_edits_quarantined" for e in _read_events(plan_dir))


def test_quarantine_blocked_session_refuses_secret_file(tmp_path: Path) -> None:
    fx = _init_repo(tmp_path)
    root, plan_dir = fx["root"], fx["plan_dir"]
    (root / ".env.local").write_text("TOKEN=xyz\n", encoding="utf-8")

    res = ah.quarantine_blocked_session_edits(plan_dir, "s03", root)
    assert res["status"] == "refused"
    assert res["rail"] == ap.RAIL_SECURITY_EGRESS_WAIVER
    assert (root / ".env.local").exists()


def test_legacy_member_commit_retry_excludes_sibling_plans_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(wt.STAGGER_MS_ENV, "0")
    fx = _init_repo(tmp_path)
    root, plan_dir = fx["root"], fx["plan_dir"]
    manifest = {
        "slug": SLUG,
        "sessions": [
            {"id": "s03", "items": ["i1"],
             "dispatch": {"parallel_group": "pg-a", "isolation": "worktree", "depends_on": []}},
            {"id": "s04", "items": ["i2"],
             "dispatch": {"parallel_group": "pg-a", "isolation": "worktree", "depends_on": []}},
        ],
        "items": [
            {"id": "i1", "touches": "src/app.py"},
            {"id": "i2", "touches": "src/other.py"},
        ],
    }
    (plan_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    pwt.ensure_plan_worktree(plan_dir, project_root=root)
    paths = wt.prepare_members(plan_dir, manifest, ["s03", "s04"], project_root=root)
    member_tree = Path(paths["s03"])

    (member_tree / "_plans" / "other").mkdir(parents=True, exist_ok=True)
    (member_tree / "_plans" / "other" / "x.txt").write_text("sibling plan\n", encoding="utf-8")
    (member_tree / "src" / "app.py").write_text("x=2\n", encoding="utf-8")
    _install_hook(
        root,
        "#!/bin/sh\n"
        'if grep -q "x=2" src/app.py; then\n'
        '  printf "x = 2\\n" > src/app.py\n'
        '  echo "ruff format: reformatted src/app.py" >&2\n'
        "  exit 1\n"
        "fi\n"
        "exit 0\n",
    )

    sha = wt.commit_member(plan_dir, manifest, "s03", "feat: member work")
    assert sha
    _, committed, _ = wt.git(["show", "--name-only", "--format=", sha], member_tree, check=True)
    assert committed.splitlines() == ["src/app.py"]


@pytest.mark.parametrize(
    "hook_output",
    [
        "ruff....Passed\nmypy.....Failed: type error",
        "ruff....Passed\ncommit-msg: ticket id required",
        "detect-private-key...Failed\nruff...Failed",
        "ruff Failed\nFile size ratchet: src/app.py grew",
        "ruff format....Passed",
        "1 file reformatted\nline-length-guard: src/app.py is over the black limit",
        "black-guard: src/app.py failed style policy",
        "isort order refused: forbidden import",
        "reformatted src/app.py but forbidden import",
        "custom hook Passed",
    ],
)
def test_strict_allowlist_refuses_unknown_or_mixed_failures_even_if_hook_only_fails_once(
    tmp_path: Path, hook_output: str,
) -> None:
    fx = _init_repo(tmp_path)
    root, plan_dir = fx["root"], fx["plan_dir"]
    (root / "src" / "app.py").write_text("x=5\n", encoding="utf-8")
    wt.git(["add", "src/app.py"], root, check=True)
    marker = tmp_path / "hook-ran-once"
    msg_file = tmp_path / "hook-msg.txt"
    msg_file.write_text(hook_output + "\n", encoding="utf-8")
    _install_hook(
        root,
        "#!/bin/sh\n"
        f'if [ ! -f "{marker}" ]; then\n'
        f'  touch "{marker}"\n'
        '  printf "x = 5\\n" > src/app.py\n'
        f'  cat "{msg_file}" >&2\n'
        "  exit 1\n"
        "fi\n"
        "exit 0\n",
    )

    rc, _, _ = ah.safe_commit_with_autofix_retry(
        root, ["commit", "-m", "blocked"], plan_dir, "s03", auto_mode=True, slug=SLUG,
    )
    assert rc != 0
    assert not _decisions(plan_dir, "s03")
    assert ap.get_auto_action_counts(plan_dir, "s03")["session_auto_actions"] == 0


def test_rename_handled_cleanly_in_auto_commit_hygiene_and_quarantine(tmp_path: Path) -> None:
    # (a) safe_commit_with_autofix_retry commits both sides of a rename
    fx = _init_repo(tmp_path / "commit_case")
    root, plan_dir = fx["root"], fx["plan_dir"]
    wt.git(["mv", "src/other.py", "src/new.py"], root, check=True)
    rc, out, err = ah.safe_commit_with_autofix_retry(
        root, ["commit", "-m", "refactor: rename"], plan_dir, "s03", auto_mode=True, slug=SLUG,
    )
    assert rc == 0, (out, err)
    assert _non_plans_status(root) == []
    _, names, _ = wt.git(["show", "--name-only", "--no-renames", "--format=", "HEAD"], root, check=True)
    assert sorted(names.splitlines()) == ["src/new.py", "src/other.py"]

    # (b) clean_worktree_for_auto_land scope-checks the rename source path
    fx2 = _init_repo(tmp_path / "hygiene_case")
    root2, plan_dir2 = fx2["root"], fx2["plan_dir"]
    wt.git(["mv", "src/other.py", "src/new.py"], root2, check=True)
    refused = ah.clean_worktree_for_auto_land(
        root2, plan_dir2, ["src/new.py"], root2 / ".git", session_id="s03",
    )
    assert refused["status"] == "refused"
    assert "src/other.py" in refused["refused"]

    cleaned = ah.clean_worktree_for_auto_land(
        root2, plan_dir2, ["src/other.py", "src/new.py"], root2 / ".git", session_id="s03",
    )
    assert cleaned["status"] == "cleaned"
    assert _non_plans_status(root2) == []

    # (c) quarantine_blocked_session_edits restores rename source even with dirty tracked _plans/
    fx3 = _init_repo(tmp_path / "quarantine_case")
    root3, plan_dir3 = fx3["root"], fx3["plan_dir"]
    (root3 / "_plans" / "t.txt").write_text("v1\n", encoding="utf-8")
    wt.git(["add", "_plans/t.txt"], root3, check=True)
    wt.git(["commit", "-q", "-m", "track plan file"], root3, check=True)
    (root3 / "_plans" / "t.txt").write_text("v2 dirty\n", encoding="utf-8")
    wt.git(["mv", "src/other.py", "src/new.py"], root3, check=True)

    qres = ah.quarantine_blocked_session_edits(plan_dir3, "s03", root3)
    assert qres["status"] == "quarantined"
    assert _non_plans_status(root3) == []
    assert (root3 / "src" / "other.py").exists()
    assert not (root3 / "src" / "new.py").exists()
    assert (root3 / "_plans" / "t.txt").read_text(encoding="utf-8") == "v2 dirty\n"


def test_quarantine_preserves_crlf_and_non_utf8_bytes_for_git_apply(tmp_path: Path) -> None:
    # (a) CRLF round-trip
    fx = _init_repo(tmp_path / "crlf")
    root, plan_dir = fx["root"], fx["plan_dir"]
    (root / "src" / "app.py").write_bytes(b"a\r\nb\r\n")
    wt.git(["add", "src/app.py"], root, check=True)
    wt.git(["commit", "-q", "-m", "crlf base"], root, check=True)

    (root / "src" / "app.py").write_bytes(b"a\r\nCHANGED\r\n")
    res = ah.quarantine_blocked_session_edits(plan_dir, "s03", root)
    assert res["status"] == "quarantined"
    assert (root / "src" / "app.py").read_bytes() == b"a\r\nb\r\n"
    rc_apply, _, err_apply = wt.git(["apply", res["unstaged_patch"]["path"]], root)
    assert rc_apply == 0, err_apply
    assert (root / "src" / "app.py").read_bytes() == b"a\r\nCHANGED\r\n"

    # (b) Non-UTF-8 bytes round-trip (no UnicodeDecodeError)
    fx2 = _init_repo(tmp_path / "latin1")
    root2, plan_dir2 = fx2["root"], fx2["plan_dir"]
    raw_latin1 = b"x = '\xe9'\n"
    (root2 / "src" / "app.py").write_bytes(raw_latin1)
    res2 = ah.quarantine_blocked_session_edits(plan_dir2, "s03", root2)
    assert res2["status"] == "quarantined"
    rc_apply2, _, err_apply2 = wt.git(["apply", res2["unstaged_patch"]["path"]], root2)
    assert rc_apply2 == 0, err_apply2
    assert (root2 / "src" / "app.py").read_bytes() == raw_latin1


def test_literal_pathspecs_bracket_filename_does_not_glob_untracked_scratch(tmp_path: Path) -> None:
    fx = _init_repo(tmp_path)
    root, plan_dir = fx["root"], fx["plan_dir"]
    bracket = root / "src" / "[ab].py"
    bracket.write_text("v = 1\n", encoding="utf-8")
    wt.git(["--literal-pathspecs", "add", "--", "src/[ab].py"], root, check=True)
    wt.git(["commit", "-q", "-m", "add bracket file"], root, check=True)

    bracket.write_text("v = 2\n", encoding="utf-8")
    (root / "src" / "a.py").write_text("untracked scratch\n", encoding="utf-8")

    res = ah.clean_worktree_for_auto_land(
        root, plan_dir, ["src/[ab].py"], root / ".git", session_id="s03",
    )
    assert res["status"] == "cleaned"
    assert res["committed"] == ["src/[ab].py"]
    assert [q["path"] for q in res["quarantined"]] == ["src/a.py"]
    _, committed, _ = wt.git(["show", "--name-only", "--format=", "HEAD"], root, check=True)
    assert committed.splitlines() == ["src/[ab].py"]


def test_auto_commit_preserves_unstaged_edits_and_works_during_merge(tmp_path: Path) -> None:
    # (a) Unstaged working-tree edits are NOT swept into HEAD
    fx = _init_repo(tmp_path / "unstaged")
    root, plan_dir = fx["root"], fx["plan_dir"]
    (root / "src" / "app.py").write_text("x = 10\n", encoding="utf-8")
    wt.git(["add", "src/app.py"], root, check=True)
    (root / "src" / "app.py").write_text("x = 999\n", encoding="utf-8")

    rc, out, err = ah.safe_commit_with_autofix_retry(
        root, ["commit", "-m", "staged only"], plan_dir, "s03", auto_mode=True, slug=SLUG,
    )
    assert rc == 0, (out, err)
    _, head_content, _ = wt.git(["show", "HEAD:src/app.py"], root, check=True)
    assert head_content == "x = 10"
    assert (root / "src" / "app.py").read_text(encoding="utf-8") == "x = 999\n"

    # (b) Works during a merge (no "cannot do a partial commit during a merge")
    fx2 = _init_repo(tmp_path / "merge")
    root2, plan_dir2 = fx2["root"], fx2["plan_dir"]
    _commit_on(root2, "side", {"src/other.py": "y = 2\n"}, "side edit", create=True)
    _commit_on(root2, "main", {"src/app.py": "x = 2\n"}, "main edit")
    wt.git(["merge", "--no-commit", "--no-ff", "side"], root2, check=True)
    rc_m, out_m, err_m = ah.safe_commit_with_autofix_retry(
        root2, ["commit", "-m", "merge side"], plan_dir2, "s03", auto_mode=True, slug=SLUG,
    )
    assert rc_m == 0, (out_m, err_m)
    assert not (root2 / ".git" / "MERGE_HEAD").exists()


def test_clean_worktree_commits_already_staged_deletion(tmp_path: Path) -> None:
    fx = _init_repo(tmp_path)
    root, plan_dir = fx["root"], fx["plan_dir"]
    wt.git(["rm", "-q", "src/app.py"], root, check=True)
    res = ah.clean_worktree_for_auto_land(root, plan_dir, ["src/app.py"], root / ".git", session_id="s03")
    assert res["status"] == "cleaned" and res["committed"] == ["src/app.py"] and _non_plans_status(root) == []
    assert wt.git(["cat-file", "-e", "HEAD:src/app.py"], root)[0] != 0


@pytest.mark.parametrize(
    ("header", "hook_id", "expected_fmt"),
    [
        ("trim trailing whitespace.................................................Failed", "trailing-whitespace", "trailing-whitespace"),
        ("fix end of files.........................................................Failed", "end-of-file-fixer", "end-of-file-fixer"),
    ],
)
def test_real_precommit_whitespace_and_eof_headers_retry_once(
    tmp_path: Path, header: str, hook_id: str, expected_fmt: str,
) -> None:
    fx = _init_repo(tmp_path)
    root, plan_dir = fx["root"], fx["plan_dir"]
    (root / "src" / "app.py").write_text("x = 2   \n", encoding="utf-8")
    wt.git(["add", "src/app.py"], root, check=True)
    _install_hook(
        root,
        "#!/bin/sh\n"
        'if grep -q "x = 2   " src/app.py; then\n'
        '  printf "x = 2\\n" > src/app.py\n'
        f'  printf "%s\\n- hook id: {hook_id}\\n- exit code: 1\\n- files were modified by this hook\\n\\nFixing src/app.py\\n" "{header}" >&2\n'
        "  exit 1\n"
        "fi\n"
        "exit 0\n",
    )

    rc, out, err = ah.safe_commit_with_autofix_retry(
        root, ["commit", "-m", "feat: whitespace fix"], plan_dir, "s03", auto_mode=True, slug=SLUG,
    )
    assert rc == 0, (out, err)
    assert (root / "src" / "app.py").read_text(encoding="utf-8") == "x = 2\n"
    events = _read_events(plan_dir)
    assert any(e["event"] == "commit_hook_autofix_retry" and e["formatter"] == expected_fmt for e in events)


def test_quarantine_blocked_session_ignores_diff_external_and_saves_valid_patch(tmp_path: Path) -> None:
    fx = _init_repo(tmp_path)
    root, plan_dir = fx["root"], fx["plan_dir"]
    wt.git(["config", "diff.external", "/usr/bin/true"], root, check=True)
    (root / "src" / "app.py").write_text("precious\n", encoding="utf-8")

    res = ah.quarantine_blocked_session_edits(plan_dir, "s03", root)
    assert res["status"] == "quarantined"
    assert res["unstaged_patch"]["present"] is True
    assert (root / "src" / "app.py").read_text(encoding="utf-8") == "x = 1\n"
    rc_apply, _, err_apply = wt.git(["apply", res["unstaged_patch"]["path"]], root)
    assert rc_apply == 0, err_apply
    assert (root / "src" / "app.py").read_text(encoding="utf-8") == "precious\n"


def test_quarantine_blocked_session_refuses_unmerged_conflicts_without_data_loss(tmp_path: Path) -> None:
    fx = _init_repo(tmp_path)
    root, plan_dir = fx["root"], fx["plan_dir"]
    _commit_on(root, "side", {"src/app.py": "side = 2\n"}, "side change", create=True)
    _commit_on(root, "main", {"src/app.py": "main = 1\n"}, "main change")
    assert wt.git(["merge", "--no-commit", "side"], root)[0] != 0
    (root / "src" / "app.py").write_text("hand resolved\n", encoding="utf-8")

    res = ah.quarantine_blocked_session_edits(plan_dir, "s03", root)
    assert res["status"] == "refused" and res["reason"] == "unmerged_conflicts"
    assert (root / "src" / "app.py").read_text(encoding="utf-8") == "hand resolved\n"
    assert ap.get_auto_action_counts(plan_dir, "s03")["session_auto_actions"] == 0


def test_auto_commit_refuses_merge_in_progress_when_plans_paths_are_staged(tmp_path: Path) -> None:
    fx = _init_repo(tmp_path)
    root, plan_dir = fx["root"], fx["plan_dir"]
    _commit_on(root, "side", {"_plans/shared.txt": "from side\n", "src/other.py": "y = 2\n"}, "side", create=True)
    _commit_on(root, "main", {"src/app.py": "x = 2\n"}, "main")
    wt.git(["merge", "--no-commit", "--no-ff", "side"], root, check=True)

    rc, _, err = ah.safe_commit_with_autofix_retry(
        root, ["commit", "-m", "merge side"], plan_dir, "s03", auto_mode=True, slug=SLUG,
    )
    assert rc != 0 and "merge" in err.lower() and (root / ".git" / "MERGE_HEAD").exists()


def test_clean_worktree_preserves_git_rm_cached_without_quarantining_file(tmp_path: Path) -> None:
    fx = _init_repo(tmp_path)
    root, plan_dir = fx["root"], fx["plan_dir"]
    wt.git(["rm", "--cached", "-q", "src/app.py"], root, check=True)
    (root / "src" / "other.py").write_text("y = 2\n", encoding="utf-8")

    res = ah.clean_worktree_for_auto_land(root, plan_dir, ["src/app.py", "src/other.py"], root / ".git", session_id="s03")
    assert res["status"] == "cleaned" and sorted(res["committed"]) == ["src/app.py", "src/other.py"]
    assert res["quarantined"] == [] and (root / "src" / "app.py").read_text(encoding="utf-8") == "x = 1\n"
    assert wt.git(["cat-file", "-e", "HEAD:src/app.py"], root)[0] != 0
    assert wt.git(["show", "HEAD:src/other.py"], root, check=True)[1] == "y = 2"


def test_clean_worktree_commits_tracked_file_inside_gitignored_folder(tmp_path: Path) -> None:
    fx = _init_repo(tmp_path)
    root, plan_dir = fx["root"], fx["plan_dir"]
    (root / ".gitignore").write_text("build/\n", encoding="utf-8")
    (root / "build").mkdir()
    (root / "build" / "k.txt").write_text("v1\n", encoding="utf-8")
    wt.git(["add", ".gitignore"], root, check=True)
    wt.git(["add", "-f", "build/k.txt"], root, check=True)
    wt.git(["commit", "-q", "-m", "track ignored file"], root, check=True)

    (root / "build" / "k.txt").write_text("v2\n", encoding="utf-8")
    res = ah.clean_worktree_for_auto_land(root, plan_dir, ["build/k.txt"], root / ".git", session_id="s03")
    assert res["status"] == "cleaned" and res["committed"] == ["build/k.txt"] and _non_plans_status(root) == []
    assert wt.git(["show", "HEAD:build/k.txt"], root, check=True)[1] == "v2"


def test_quarantine_refuses_directory_and_dangling_symlinks_before_any_mutation(tmp_path: Path) -> None:
    fx = _init_repo(tmp_path / "dir_symlink")
    root, plan_dir = fx["root"], fx["plan_dir"]
    _stage_file(root, "src/app.py", "x = 77\n")
    (root / "vendor_real").mkdir()
    (root / "vendor_real" / "lib.js").write_text("module.exports = 1;\n", encoding="utf-8")
    os.symlink("vendor_real", root / "node_modules")

    res = ah.quarantine_blocked_session_edits(plan_dir, "s03", root)
    assert res["status"] == "refused" and res["reason"] == "unsupported_untracked_entry" and res["sidecar"] is None
    assert not (root / ".git" / ah.QUARANTINE_DIR).exists()
    assert wt.git(["diff", "--cached", "--name-only"], root)[1].splitlines() == ["src/app.py"]
    assert not _decisions(plan_dir, "s03") and ap.get_auto_action_counts(plan_dir, "s03")["session_auto_actions"] == 0

    fx2 = _init_repo(tmp_path / "dangling_symlink")
    root2, plan_dir2 = fx2["root"], fx2["plan_dir"]
    (root2 / "a_scratch.txt").write_text("keep me intact\n", encoding="utf-8")
    os.symlink("does_not_exist_target", root2 / "z_dangling_link")

    res2 = ah.clean_worktree_for_auto_land(root2, plan_dir2, ["src/app.py"], root2 / ".git", session_id="s03")
    assert res2["status"] == "refused" and res2["reason"] == "unsupported_untracked_entry"
    assert "z_dangling_link" in res2["refused"]
    assert (root2 / "a_scratch.txt").read_text(encoding="utf-8") == "keep me intact\n"
    assert not (root2 / ".git" / ah.QUARANTINE_DIR).exists()
    assert ap.get_auto_action_counts(plan_dir2, "s03")["session_auto_actions"] == 0


def test_autofix_retry_refuses_when_modified_file_was_partially_staged(tmp_path: Path) -> None:
    fx = _init_repo(tmp_path)
    root, plan_dir = fx["root"], fx["plan_dir"]
    _stage_file(root, "src/app.py", "x=2\n")
    (root / "src" / "app.py").write_text("x=2\nNOT_STAGED = 1\n", encoding="utf-8")
    marker = tmp_path / "fmt-once"
    _install_hook(
        root,
        f'#!/bin/sh\nif [ ! -f "{marker}" ]; then touch "{marker}"\n'
        '  printf "x = 2\\nNOT_STAGED = 1\\n" > src/app.py\n'
        '  echo "ruff format: reformatted src/app.py" >&2; exit 1\nfi\nexit 0\n',
    )
    rc, _, _ = ah.safe_commit_with_autofix_retry(
        root, ["commit", "-m", "partial"], plan_dir, "s03", auto_mode=True, slug=SLUG,
    )
    assert rc != 0 and "NOT_STAGED" not in wt.git(["show", "HEAD:src/app.py"], root, check=True)[1]
    assert not _decisions(plan_dir, "s03") and ap.get_auto_action_counts(plan_dir, "s03")["session_auto_actions"] == 0


def test_clean_worktree_failed_commit_keeps_prestaged_new_file_staged_across_rerun(tmp_path: Path) -> None:
    fx = _init_repo(tmp_path)
    root, plan_dir = fx["root"], fx["plan_dir"]
    new_file = _stage_file(root, "src/new.py", "val = 1\n")
    _install_hook(root, '#!/bin/sh\necho "mypy: type error" >&2\nexit 1\n')

    res1 = ah.clean_worktree_for_auto_land(root, plan_dir, ["src/new.py"], root / ".git", session_id="s03")
    assert res1["status"] == "commit_failed"
    assert "A  src/new.py" in _non_plans_status(root) and "?? src/new.py" not in _non_plans_status(root)

    res2 = ah.clean_worktree_for_auto_land(root, plan_dir, ["src/new.py"], root / ".git", session_id="s03")
    assert res2["status"] == "commit_failed" and res2["quarantined"] == []
    assert new_file.exists() and "A  src/new.py" in _non_plans_status(root)
