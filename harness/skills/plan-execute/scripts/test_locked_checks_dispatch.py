"""UV-02 — Claude and Codex dispatch wiring for external locked-check uv environments.

Covers:
  (a) plan_scope.dispatch_preamble across isolated plan, parallel-group member, and
      --no-isolate locked sessions, plus byte-for-byte identity on non-locked sessions;
  (b) codex_command._codex_worktree_files missing-worktree guard when a locked
      session's --no-isolate uv preamble is non-empty;
  (c) end-to-end run.cmd_begin across BOTH Codex funnels (harness='codex' and
      Claude-orchestrated Codex backend) on isolated and --no-isolate sessions:
      worker-only writable_roots, worker-only uv_preamble_note, zero changes on
      unlocked sessions, deduplication/sandbox rules, and LockRefused ->
      UnroutableCodexSession mapping.

Run: scripts/pytest-m -q skills/plan-execute/scripts/test_locked_checks_dispatch.py
"""
import json
import os
import pwd
import shlex
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unicodedata
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS.parent.parent / "plan-builder" / "scripts"))

import build_plan  # noqa: E402
import codex_command as cc  # noqa: E402
import locked_checks as lc  # noqa: E402
import manifest_io as mio  # noqa: E402
import plan_scope as ps  # noqa: E402
import run  # noqa: E402
import run_state_io as rsi  # noqa: E402
import uv_envs  # noqa: E402
import worktree as wt  # noqa: E402
from ssot_policy import UnroutableCodexSession  # noqa: E402

LOCKED = "tests/test_locked.py"
REAL_TEMP_ROOTS = uv_envs.temp_roots


@pytest.fixture(autouse=True)
def _no_temp_roots(monkeypatch):
    """conftest.py puts every uv root under the temp folder, which uv_root() refuses.
    These tests check everything else, so no folder counts as temp here; the
    temp-root refusal tests restore REAL_TEMP_ROOTS."""
    monkeypatch.setattr(uv_envs, "temp_roots", lambda: ())


@pytest.fixture(autouse=True)
def _clean_git_env(monkeypatch):
    for k in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        monkeypatch.delenv(k, raising=False)


def _git(root, *args):
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=root, check=True, capture_output=True, text=True,
    ).stdout.strip()


def _build_repo_plan(tmp_path, sessions, items):
    """Build a schema-v8 git-backed plan with a committed locked test file."""
    root = tmp_path / "proj"
    (root / "tests").mkdir(parents=True)
    (root / "src").mkdir()
    (root / "src" / "a.py").write_text("A = 1\n")
    (root / "src" / "b.py").write_text("B = 1\n")
    (root / LOCKED).write_text("def test_ok():\n    assert 1 + 1 == 2\n")
    (root / ".gitignore").write_text("__pycache__/\n")
    cl = root / ".claude"
    cl.mkdir()
    (cl / "deploy-targets.json").write_text("{}")
    (cl / "eval-gates.json").write_text(json.dumps(
        {"mark": {"kind": "argv", "argv": ["true"]}}
    ))
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "base")

    spec = {
        "title": "Locked uv dispatch fixture",
        "plan_schema_version": 8,
        "created": "2026-12-01",
        "categories": [{"key": "w", "label": "Work"}],
        "items": [
            {"id": i["id"], "title": i["id"].upper(), "category": "w",
             "touches": i["touches"],
             "prior_art": {"decision": "build", "source": "fixture"}}
            for i in items
        ],
        "sessions": sessions,
        "infographic": {
            "type": "phase-journey",
            "phases": [{"id": "p1", "label": "P1", "items": [i["id"] for i in items]}],
        },
    }
    plan_dir = root / "_plans" / "uv-dispatch"
    build_plan.build(spec, plan_dir, project_root=str(root))
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "plan")
    return plan_dir, root


def _two_session_plan(tmp_path):
    """s01 is locked; s02 is unlocked."""
    items = [{"id": "it-1", "touches": "src/a.py"}, {"id": "it-2", "touches": "src/b.py"}]
    sessions = [
        {"id": "s01", "title": "Locked", "task_class": "standard_build",
         "items": ["it-1"], "prompt": "work s01",
         "dispatch": {"subagent_type": None, "depends_on": []},
         "verify": {"gates": ["mark"], "locked": [LOCKED]}},
        {"id": "s02", "title": "Unlocked", "task_class": "standard_build",
         "items": ["it-2"], "prompt": "work s02",
         "dispatch": {"subagent_type": None, "depends_on": []}},
    ]
    return _build_repo_plan(tmp_path, sessions, items)


def _parallel_plan(tmp_path):
    """Parallel group `g`: s01 locked member, s02 unlocked member, s03 integration."""
    items = [
        {"id": "it-1", "touches": "src/a.py"},
        {"id": "it-2", "touches": "src/b.py"},
        {"id": "it-3", "touches": "src"},
    ]
    sessions = [
        {"id": "s01", "title": "Locked member", "task_class": "standard_build",
         "items": ["it-1"], "prompt": "member s01",
         "dispatch": {"subagent_type": None, "parallel_group": "g",
                      "isolation": "worktree", "depends_on": []},
         "verify": {"gates": ["mark"], "locked": [LOCKED]}},
        {"id": "s02", "title": "Unlocked member", "task_class": "standard_build",
         "items": ["it-2"], "prompt": "member s02",
         "dispatch": {"subagent_type": None, "parallel_group": "g",
                      "isolation": "worktree", "depends_on": []}},
        {"id": "s03", "title": "Integrate", "task_class": "standard_build",
         "items": ["it-3"], "prompt": "integrate",
         "dispatch": {"subagent_type": None, "integrates_group": "g",
                      "depends_on": ["s01", "s02"]},
         "verify": {"gates": ["mark"]},
         "post_session": {"git": "none"}},
    ]
    plan_dir, root = _build_repo_plan(tmp_path, sessions, items)
    mpath = plan_dir / "manifest.json"
    man = json.loads(mpath.read_text())
    for idx, i in enumerate(items):
        man["items"][idx]["touches"] = i["touches"]
    man["sessions"][0]["dispatch"].update(parallel_group="g", isolation="worktree")
    man["sessions"][1]["dispatch"].update(parallel_group="g", isolation="worktree")
    man["sessions"][2]["dispatch"]["integrates_group"] = "g"
    mpath.write_text(json.dumps(man, indent=2))
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "parallel metadata")
    return plan_dir, root


def _parse_writable_roots(cmd):
    toks = shlex.split(cmd)
    hits = [toks[i + 1] for i, t in enumerate(toks)
            if t == "-c" and "sandbox_workspace_write.writable_roots=" in toks[i + 1]]
    if not hits:
        return None
    assert len(hits) == 1
    return tomllib.loads(hits[0])["sandbox_workspace_write"]["writable_roots"]


def _stdin_prompt_path(cmd):
    toks = shlex.split(cmd)
    idx = toks.index("<") if "<" in toks else -1
    if idx != -1:
        return Path(toks[idx + 1])
    raw = cmd.rsplit("< ", 1)[1].split(" > ")[0].strip()
    return Path(shlex.split(raw)[0])


def _exported(text):
    """Run the notice's export lines in sh and read the two values back."""
    lines = "\n".join(ln for ln in text.splitlines() if ln.startswith("export "))
    out = subprocess.run(["sh", "-c", lines + '\nprintf "%s\\n%s" "$UV_PROJECT_ENVIRONMENT" '
                          '"$UV_CACHE_DIR"'], capture_output=True, text=True, check=True).stdout
    venv, cache = out.split("\n")
    return {"UV_PROJECT_ENVIRONMENT": venv, "UV_CACHE_DIR": cache}


def _assert_worker_only_uv_note(text, plan_dir, sid, write_root):
    want_venv = lc.uv_venv_path(plan_dir, sid, write_root=write_root, role="worker")
    want_cache = lc.uv_cache_dir(plan_dir, sid, write_root=write_root, role="worker")
    assert f"UV_PROJECT_ENVIRONMENT={want_venv}" in text
    assert f"UV_CACHE_DIR={want_cache}" in text
    assert "/worker/" in str(want_venv)
    assert "/gate/" not in text and "gate-cache" not in text


# --------------------------------------------------------------------------
# (a) Claude / plan_scope.dispatch_preamble: isolated, parallel-member, --no-isolate
# --------------------------------------------------------------------------
def test_dispatch_preamble_isolated_plan_locked_vs_unlocked(tmp_path, capsys, ssot):
    ssot("anthropic")
    plan_dir, _ = _two_session_plan(tmp_path)
    run.cmd_begin(plan_dir, ["s01", "s02"])
    batch = {m["id"]: m for m in json.loads(capsys.readouterr().out)["batch"]}
    by_id = mio.session_by_id(mio.load_manifest(plan_dir))
    plan_wt = ps.plan_worktree(plan_dir)
    assert plan_wt and Path(plan_wt).is_dir()

    p1 = ps.dispatch_preamble(plan_dir, by_id["s01"], "s01", None)
    assert "## PLAN ISOLATION" in p1
    _assert_worker_only_note_and_prompt(p1, batch["s01"]["prompt_text"], plan_dir, "s01", plan_wt)

    p2 = ps.dispatch_preamble(plan_dir, by_id["s02"], "s02", None)
    want_unlocked = ps.plan_preamble(
        plan_wt, ps.plan_branch(plan_dir), ps.pinned_base(plan_dir), Path(plan_dir).resolve()
    ) + "\n---\n\n"
    assert p2 == want_unlocked
    assert "UV_PROJECT_ENVIRONMENT" not in p2
    orig_s02 = (plan_dir / "sessions" / "s02.prompt.md").read_text()
    assert batch["s02"]["prompt_text"] == want_unlocked + ps.CLAUDE_DISPATCH_GUIDANCE + orig_s02
    run.cmd_release(plan_dir)


def _assert_owner_marker(marker, plan_dir, sid, write_root):
    """owner.json: a 0o600 regular file naming the plan, session and write root;
    returns (content, inode, mtime) so a caller can show it was written once."""
    st = marker.lstat()
    assert marker.is_file() and not marker.is_symlink() and st.st_mode & 0o777 == 0o600
    rec = json.loads(marker.read_text())
    assert rec["plan_dir"] == str(Path(plan_dir).resolve()) and rec["session_id"] == sid
    assert rec["write_root"] == str(Path(write_root).resolve()) and rec["created"]
    for d in ("worker", "worker-cache"):
        assert (marker.parent / d).stat().st_mode & 0o777 == 0o700
    assert not list(marker.parent.glob(".owner.*"))   # no temp file left behind
    return rec, st.st_ino, st.st_mtime_ns


def _assert_worker_only_note_and_prompt(preamble, prompt_text, plan_dir, sid, write_root):
    _assert_worker_only_uv_note(preamble, plan_dir, sid, write_root)
    _assert_worker_only_uv_note(prompt_text, plan_dir, sid, write_root)
    assert prompt_text.startswith(preamble + ps.CLAUDE_DISPATCH_GUIDANCE)


def test_dispatch_preamble_parallel_member_locked_vs_unlocked(tmp_path, capsys, ssot):
    ssot("anthropic")
    plan_dir, root = _parallel_plan(tmp_path)
    run.cmd_begin(plan_dir, ["s01", "s02"])
    batch = {m["id"]: m for m in json.loads(capsys.readouterr().out)["batch"]}
    by_id = mio.session_by_id(mio.load_manifest(plan_dir))

    wt1 = Path(batch["s01"]["worktree"])
    wt2 = Path(batch["s02"]["worktree"])
    assert wt1 != wt2 and wt1 != root

    p1 = ps.dispatch_preamble(plan_dir, by_id["s01"], "s01", wt1)
    assert "## WORKTREE ISOLATION" in p1
    _assert_worker_only_note_and_prompt(p1, batch["s01"]["prompt_text"], plan_dir, "s01", wt1)
    # Member write_root produces a distinct key from the shared root.
    assert lc.uv_venv_base(plan_dir, "s01", write_root=wt1) != lc.uv_venv_base(
        plan_dir, "s01", write_root=root
    )

    state = wt.load_state(plan_dir, "g") or {}
    outer = Path(plan_dir).resolve()
    want_s02 = (
        wt.prompt_preamble(
            wt2, wt.member_branch("g", "s02", state.get("plan_slug")), state.get("base_ref", "")
        )
        + f"\nPlan directory (OUTER, not the copy inside the worktree): `{outer}`\n"
        + f"Evidence paths you declare as `_evidence/...` resolve in `{outer}` "
        + "— write them there, never inside the worktree.\n\n---\n\n"
    )
    p2 = ps.dispatch_preamble(plan_dir, by_id["s02"], "s02", wt2)
    assert p2 == want_s02
    assert "UV_PROJECT_ENVIRONMENT" not in p2
    run.cmd_release(plan_dir)


def test_dispatch_preamble_no_isolate_locked_vs_unlocked(tmp_path, capsys, ssot):
    ssot("anthropic")
    plan_dir, root = _two_session_plan(tmp_path)
    run.cmd_begin(plan_dir, ["s01", "s02"], isolate=False)
    batch = {m["id"]: m for m in json.loads(capsys.readouterr().out)["batch"]}
    by_id = mio.session_by_id(mio.load_manifest(plan_dir))
    assert ps.plan_worktree(plan_dir) is None

    marker = lc.uv_venv_base(plan_dir, "s01", write_root=root) / "owner.json"
    first = _assert_owner_marker(marker, plan_dir, "s01", root)   # written by begin's prompt
    p1 = ps.dispatch_preamble(plan_dir, by_id["s01"], "s01", None)
    assert p1.endswith("\n\n---\n\n")
    _assert_worker_only_note_and_prompt(p1, batch["s01"]["prompt_text"], plan_dir, "s01", root)
    assert _assert_owner_marker(marker, plan_dir, "s01", root) == first   # written once

    p2 = ps.dispatch_preamble(plan_dir, by_id["s02"], "s02", None)
    assert p2 == ""
    orig_s02 = (plan_dir / "sessions" / "s02.prompt.md").read_text()
    assert batch["s02"]["prompt_text"] == ps.CLAUDE_DISPATCH_GUIDANCE + orig_s02
    run.cmd_release(plan_dir)


# --------------------------------------------------------------------------
# (b) codex_command missing-worktree guard when locked --no-isolate preamble != ""
# --------------------------------------------------------------------------
def test_codex_missing_worktree_guard_raises_when_locked_preamble_is_nonempty(tmp_path, ssot):
    ssot("anthropic")
    plan_dir, _ = _two_session_plan(tmp_path)
    rsi.save_state(plan_dir, {"plan_isolation": {"enabled": False}})
    s01 = mio.session_by_id(mio.load_manifest(plan_dir))["s01"]
    # Known positive: dispatch_preamble is now non-empty even with no worktree.
    assert ps.plan_worktree(plan_dir) is None
    assert ps.dispatch_preamble(plan_dir, s01, "s01", None) != ""

    stray_wt = tmp_path / "stray-wt"
    stray_wt.mkdir()
    prompt_file = plan_dir / "sessions" / "s01.prompt.md"
    with pytest.raises(wt.WorktreeError, match="no pinned worktree state"):
        cc._codex_worktree_files(plan_dir, s01, prompt_file, stray_wt, "stamp1")


# --------------------------------------------------------------------------
# (c) Both Codex funnels (isolated + --no-isolate), worker-only roots, LockRefused
# --------------------------------------------------------------------------
def _assert_locked_codex_roots(roots, plan_dir, sid, write_root, uv_root):
    base = lc.uv_venv_base(plan_dir, sid, write_root=write_root)
    want = [str(base / "worker"), str(base / "worker-cache")]
    assert roots == want
    assert (base / "worker").is_dir() and (base / "worker-cache").is_dir()
    assert not (base / "gate").exists() and not (base / "gate-cache").exists()
    forbidden = {str(uv_root), str(base), str(base / "gate"), str(base / "gate-cache")}
    assert not (set(roots) & forbidden)
    assert all("/gate" not in r and "gate-cache" not in r for r in roots)


@pytest.mark.parametrize("isolate", [True, False])
def test_codex_funnel_one_isolated_and_no_isolate_locked_vs_unlocked(
    tmp_path, monkeypatch, capsys, ssot, isolate
):
    ssot("anthropic")
    monkeypatch.delenv(run._CODEX_SANDBOX_ENV, raising=False)
    uv_root = tmp_path / "uv-venvs"
    plan_dir, root = _two_session_plan(tmp_path)

    run.cmd_begin(plan_dir, ["s01", "s02"], harness="codex", isolate=isolate)
    batch = {m["id"]: m for m in json.loads(capsys.readouterr().out)["batch"]}
    wr = Path(batch["s01"]["worktree"]) if isolate else root

    roots = _parse_writable_roots(batch["s01"]["dispatch_cmd"])
    assert batch["s01"]["codex_shell_grant"]["writable_roots"] == roots
    _assert_locked_codex_roots(roots, plan_dir, "s01", wr, uv_root)
    if batch["s01"].get("fallback_cmd"):
        assert _parse_writable_roots(batch["s01"]["fallback_cmd"]) == roots
    note = Path(batch["s01"]["prompt_file"]).read_text()
    _assert_worker_only_uv_note(note, plan_dir, "s01", wr)
    exported = _exported(note)   # one grant, one notice: the same worker folders
    assert str(Path(exported["UV_PROJECT_ENVIRONMENT"]).parent) == roots[0]
    assert exported["UV_CACHE_DIR"] == roots[1]
    marker = lc.uv_venv_base(plan_dir, "s01", write_root=wr) / "owner.json"
    _assert_owner_marker(marker, plan_dir, "s01", wr)

    assert batch["s02"]["codex_shell_grant"] is None
    assert _parse_writable_roots(batch["s02"]["dispatch_cmd"]) is None
    s02_prompt = Path(batch["s02"]["prompt_file"])
    assert "UV_PROJECT_ENVIRONMENT" not in s02_prompt.read_text()
    if not isolate:
        assert s02_prompt == plan_dir / "sessions" / "s02.prompt.md"
    run.cmd_release(plan_dir)


@pytest.mark.parametrize("isolate", [True, False])
def test_codex_funnel_two_isolated_and_no_isolate_locked_vs_unlocked(
    tmp_path, capsys, ssot, isolate
):
    ssot("openai")
    uv_root = tmp_path / "uv-venvs"
    plan_dir, root = _two_session_plan(tmp_path)

    run.cmd_begin(plan_dir, ["s01", "s02"], harness="claude", isolate=isolate)
    batch = {m["id"]: m for m in json.loads(capsys.readouterr().out)["batch"]}
    assert batch["s01"]["backend"] == "codex" and batch["s02"]["backend"] == "codex"
    wr = Path(ps.plan_worktree(plan_dir)) if isolate else root

    roots = _parse_writable_roots(batch["s01"]["codex_cmd"])
    _assert_locked_codex_roots(roots, plan_dir, "s01", wr, uv_root)
    s01_prompt = _stdin_prompt_path(batch["s01"]["codex_cmd"])
    _assert_worker_only_uv_note(s01_prompt.read_text(), plan_dir, "s01", wr)

    assert _parse_writable_roots(batch["s02"]["codex_cmd"]) is None
    s02_prompt = _stdin_prompt_path(batch["s02"]["codex_cmd"])
    assert "UV_PROJECT_ENVIRONMENT" not in s02_prompt.read_text()
    if not isolate:
        assert s02_prompt == plan_dir / "sessions" / "s02.prompt.md"
    run.cmd_release(plan_dir)


def _declare(session, *roots):
    return {**session, "dispatch": {"codex_shell": {"writable_roots": [str(r) for r in roots]}}}


def test_codex_shell_grant_backcompat_dedup_and_sandbox_modes(tmp_path):
    plan_dir, root = _two_session_plan(tmp_path)
    s01 = mio.session_by_id(mio.load_manifest(plan_dir))["s01"]
    base = lc.uv_venv_base(plan_dir, "s01", write_root=root)

    # 1-arg back-compat stays None.
    assert cc._codex_shell_grant(s01) is None

    # A declared root outside the uv root is kept, and the worker roots follow it.
    extra = tmp_path / "extra"
    extra.mkdir()
    grant = cc._codex_shell_grant(_declare(s01, extra, extra), plan_dir=plan_dir, write_root=root)
    assert grant["writable_roots"] == [
        str(extra.resolve()), str(extra.resolve()), str(base / "worker"), str(base / "worker-cache")
    ]

    # Unnecessary on danger-full-access; forbidden on read-only.
    full = {**s01, "dispatch": {"codex_shell": {"sandbox": "danger-full-access"},
                                "guards_irreversible": True}}
    fg = cc._codex_shell_grant(full, plan_dir=plan_dir, write_root=root)
    assert fg["sandbox"] == "danger-full-access" and fg["writable_roots"] == []
    assert fg["supersedes"] is False

    ro = {**s01, "dispatch": {"codex_shell": {"sandbox": "read-only"}}}
    with pytest.raises(UnroutableCodexSession):
        cc._codex_shell_grant(ro, plan_dir=plan_dir, write_root=root)


@pytest.mark.parametrize("sid", ["s01", "s02"])
@pytest.mark.parametrize("reach", ["equals", "contains", "inside", "case-alias",
                                   "absent-case-alias", "link-dotdot", "absent-firmlink",
                                   "absent-firmlink-child", "absent-nfd-alias"])
def test_a_declared_grant_that_reaches_the_uv_root_is_refused(tmp_path, monkeypatch, sid, reach):
    """Locked or not, a declared writable root that equals, contains or sits inside
    the uv root would hand the worker the gate's environment: unroutable, and the
    message names the fix."""
    plan_dir, root = _two_session_plan(tmp_path)
    session = mio.session_by_id(mio.load_manifest(plan_dir))[sid]
    uv_root = tmp_path / "uv-venvs"
    if reach not in ("absent-case-alias", "link-dotdot"):   # absent: no root yet at the check
        uv_root.mkdir(exist_ok=True)
    declared = {"equals": uv_root, "contains": tmp_path,
                "inside": uv_root / "0123456789abcdef" / "gate",
                "case-alias": tmp_path.parent / tmp_path.name.swapcase() / "uv-venvs",
                "absent-case-alias": uv_root.parent / "UV-VENVS"}.get(reach)
    if reach == "absent-case-alias":
        assert declared is not None and not uv_root.exists() and not declared.exists()
    want = r"narrower folder.*~/\.gearbox-state/<subfolder>"
    if reach == "link-dotdot":   # the ROOT reads <tmp>/d/uv-venvs as text, <tmp>/uv-venvs to the OS
        (tmp_path / "d").mkdir()
        (tmp_path / "x").mkdir()
        (tmp_path / "d" / "lnk").symlink_to(tmp_path / "x")
        monkeypatch.setenv(lc.UV_ROOT_ENV, f"{tmp_path}/d/lnk/../uv-venvs")
        declared, want = uv_root, "must not contain a '..'"
    if reach == "case-alias" and declared is not None and not declared.exists():
        pytest.skip("case-sensitive volume: no case alias of the uv root exists")
    if reach == "absent-nfd-alias":   # APFS ignores Unicode normalisation: one name
        nfc, nfd = (unicodedata.normalize(f, "café") for f in ("NFC", "NFD"))
        monkeypatch.setenv(lc.UV_ROOT_ENV, str(tmp_path / nfc))
        declared = tmp_path / nfd
    probe = None
    if reach.startswith("absent-firmlink"):   # REAL temp_roots: the root sits under HOME
        if not Path("/System/Volumes/Data").is_dir():
            pytest.skip("no /System/Volumes/Data firmlink volume on this host")
        monkeypatch.setattr(uv_envs, "temp_roots", REAL_TEMP_ROOTS)
        probe = Path(pwd.getpwuid(os.getuid()).pw_dir) / f".uvfl-probe-{os.getpid()}"
        try:
            probe.mkdir(mode=0o700)
        except OSError:
            pytest.skip("no writable home folder outside the temp folders")
        absent = Path(os.path.realpath(probe)) / "uv"
        monkeypatch.setenv(lc.UV_ROOT_ENV, str(absent))
        declared = f"/System/Volumes/Data{absent}" + ("/gate" if reach.endswith("child") else "")
    try:
        with pytest.raises(UnroutableCodexSession, match=want):
            cc._codex_shell_grant(_declare(session, declared), plan_dir=plan_dir,
                                  write_root=root)
    finally:
        if probe:
            shutil.rmtree(probe, ignore_errors=True)


def test_an_unlocked_grant_survives_python_finding_no_temp_folder(tmp_path, monkeypatch):
    """REAL temp_roots with tempfile.gettempdir() raising: the grant is still checked."""
    plan_dir, root = _two_session_plan(tmp_path)
    s02 = mio.session_by_id(mio.load_manifest(plan_dir))["s02"]
    monkeypatch.setattr(uv_envs, "temp_roots", REAL_TEMP_ROOTS)
    monkeypatch.setenv(lc.UV_ROOT_ENV, str(Path(pwd.getpwuid(os.getuid()).pw_dir) / f".uvnt-probe-{os.getpid()}-absent"))

    def no_temp():
        raise FileNotFoundError("no usable temporary directory found")
    monkeypatch.setattr(tempfile, "gettempdir", no_temp)
    extra = tmp_path / "extra"
    extra.mkdir()
    grant = cc._codex_shell_grant(_declare(s02, extra), plan_dir=plan_dir, write_root=root)
    assert str(extra.resolve()) in grant["writable_roots"]


@pytest.mark.parametrize("row", ["pre-v8", "v8", "no-manifest", "unreadable"])
def test_is_locked_has_one_answer_per_manifest_state(tmp_path, row):
    """The four rows of uv_envs.is_locked's table."""
    import uv_envs as uve
    session = {"id": "s01", "verify": {"locked": [LOCKED]}}
    version = 7 if row == "pre-v8" else 8
    if row == "unreadable":
        (tmp_path / "manifest.json").write_text("{not json")
    elif row != "no-manifest":
        (tmp_path / "manifest.json").write_text(json.dumps(
            {"plan_schema_version": version, "sessions": [session]}))
    if row == "unreadable":
        with pytest.raises(uve.LockRefused, match="cannot read the manifest"):
            uve.is_locked(tmp_path, "s01", session)
        return
    assert uve.is_locked(tmp_path, "s01", session) is (row != "pre-v8")
    assert uve.is_locked(tmp_path, "s01") is (row == "v8")   # no session: the manifest decides
    assert uve.is_locked(tmp_path, "s02", {"id": "s02"}) is False


@pytest.mark.parametrize("harness,provider,isolate", [
    ("codex", "anthropic", True),
    ("codex", "anthropic", False),
    ("claude", "openai", False),
])
def test_codex_begin_maps_lock_refused_to_unroutable(
    tmp_path, monkeypatch, capsys, ssot, harness, provider, isolate
):
    ssot(provider)
    monkeypatch.delenv(run._CODEX_SANDBOX_ENV, raising=False)
    plan_dir, root = _two_session_plan(tmp_path)

    real_target = tmp_path / "real-uv"
    real_target.mkdir()
    (tmp_path / "uv-venvs").symlink_to(real_target)

    s01 = mio.session_by_id(mio.load_manifest(plan_dir))["s01"]
    with pytest.raises(UnroutableCodexSession, match="symlink"):
        cc._codex_shell_grant(s01, plan_dir=plan_dir, write_root=root)
    assert list(real_target.iterdir()) == []

    with pytest.raises(SystemExit):
        run.cmd_begin(plan_dir, ["s01"], harness=harness, isolate=isolate)
    payload = json.loads(capsys.readouterr().out)
    assert payload["action"] == "blocked"
    assert "symlink" in payload["unroutable"]["s01"]
    assert rsi.load_state(plan_dir)["halt"]["set"] is True
    assert list(real_target.iterdir()) == []
