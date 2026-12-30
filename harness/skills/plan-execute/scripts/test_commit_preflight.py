"""Tests for commit_preflight.py pre-truncation classification and staged preflight."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

import commit_preflight as cpf  # noqa: E402


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-c", "user.name=tester", "-c", "user.email=tester@example.com", *args],
        cwd=str(repo), capture_output=True, text=True, check=True, timeout=60,
    )


def _init_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "README.md").write_text("hello\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-qm", "init")
    return repo


def test_mixed_failure_preserves_earlier_hard_stop():
    """Hard stop early in >40 KB mixed output must beat late repairable check and redact secrets."""
    fake_tok = "ghp_" + "A" * 36
    fake_url = "https://alice:" + "demoPass123" + "@example.com/org/repo.git"
    filler = ("info: processing staged file line\n" * 1500)  # >48 KB
    assert len(filler) > 40_000

    stdout = f"COMMIT BLOCKED: gitleaks found secret {fake_tok} in {fake_url}\n{filler}"
    stderr = f"{filler}\nCOMMIT BLOCKED: ruff found errors in staged content\nfoo.py:1:1: F401 unused\n"

    res = cpf.classify_commit_failure(stdout, stderr)
    assert res["check_id"] == "gitleaks"
    assert res["repairable"] is False
    assert "gitleaks" in res["hard_stops"]
    assert "ruff" in res["repairable_checks"]
    assert res["halt_tag"].startswith("[gitleaks] ")
    assert fake_tok not in res["excerpt"]
    assert "demoPass123" not in res["excerpt"]
    assert "REDACTED" in res["excerpt"]


@pytest.mark.parametrize("check_id,sample", [
    ("ruff", "COMMIT BLOCKED: ruff found errors in the staged content"),
    ("check_types", "COMMIT BLOCKED: check_types — a staged file adds a type error"),
    ("check_file_sizes", "COMMIT BLOCKED: check_file_sizes — this commit grows code past its bound."),
    ("check_function_lengths", "COMMIT BLOCKED: check_function_lengths — this commit grows code past its bound."),
    ("check_complexity", "COMMIT BLOCKED: check_complexity — this commit grows code past its bound."),
    ("check_subprocess_results", "COMMIT BLOCKED: check_subprocess_results — this commit grows code past its bound."),
    ("check_shared_append", "COMMIT BLOCKED: check_shared_append — this commit grows code past its bound."),
    ("check_lock_lifecycle", "COMMIT BLOCKED: check_lock_lifecycle — this commit grows code past its bound."),
    ("check_path_containment", "COMMIT BLOCKED: check_path_containment — this commit grows code past its bound."),
    ("check_bare_noqa", "COMMIT BLOCKED: check_bare_noqa — this commit grows code past its bound."),
    ("check_decode_guard", "COMMIT BLOCKED: check_decode_guard — this commit grows code past its bound."),
    ("check_shell_path_quoting", "COMMIT BLOCKED: check_shell_path_quoting — this commit grows code past its bound."),
    ("check_context_size", "COMMIT BLOCKED: check_context_size — this commit grows an always-loaded file."),
    ("doc_check", "COMMIT BLOCKED: doc_check — an operating doc names a path that does not exist"),
    ("verify-routing", "FATAL: verify-routing.sh failed — commit blocked. Never --no-verify."),
    ("render-codex-instructions", "COMMIT BLOCKED: the Codex render is stale (see the line above)."),
    ("test_safe_json_adoption", "COMMIT BLOCKED: test_safe_json_adoption — a JSON reader does not use safe_json"),
    ("test_fail_closed_guards", "FAILED scripts/test_fail_closed_guards.py::test_registry_covers_decision_entry_points"),
    ("test_untrusted_block", "FAILED skills/plan-execute/scripts/test_untrusted_block.py::test_no_prompt_builder"),
    ("check_port_coverage", "COMMIT BLOCKED: check_port_coverage — a required Codex port phrase is missing"),
    ("check_mods", "COMMIT BLOCKED: check_mods — a plugin check fails on the staged files"),
    ("test_wa_ledger", "FATAL: docs/worth-adopting/ledger/ failed test_wa_ledger.py — commit blocked."),
    ("trailing-whitespace", "trim trailing whitespace.................................................Failed"),
    ("end-of-file-fixer", "fix end of files.........................................................Failed"),
])
def test_repository_repairable_hook_inventory(check_id, sample):
    res = cpf.classify_commit_failure("", sample)
    assert res["check_id"] == check_id
    assert res["repairable"] is True
    assert res["halt_tag"].startswith(f"[{check_id}] ")


@pytest.mark.parametrize("check_id,header", [
    ("check_file_sizes", "File Size Violations (2 BLOCKING, staged)"),
    ("check_function_lengths", "Function Length Violations (1 BLOCKING, staged)"),
    ("check_complexity", "Complexity Violations (1 BLOCKING, staged)"),
    ("check_shared_append", "plain append with no lock (1 BLOCKING)"),
    ("check_subprocess_results", "subprocess.run result never read (1 BLOCKING)"),
    ("check_bare_noqa", "bare # noqa: BLE001 without reason (2 BLOCKING)"),
    ("check_path_containment", "unguarded derived-path write (1 BLOCKING)"),
    ("check_lock_lifecycle", "unlocked state rewrite / broken lock lifecycle (1 BLOCKING)"),
    ("check_decode_guard", "JSON reader with an unguarded decode (1 BLOCKING)"),
    ("check_decode_guard", "JSON reader that splits records with splitlines (1 BLOCKING)"),
    ("check_shell_path_quoting", "unquoted shell path or space-split git output (12 BLOCKING)"),
])
def test_staged_ratchet_diagnostics_identify_their_own_checker(check_id, header):
    output = f"\n=== {header} ===\n  src/file.py:174  compute() 118 lines [LIMIT=100]\n"
    classified = cpf.classify_commit_failure(output, "")
    assert classified["check_id"] == check_id and classified["repairable"]
    result = cpf._record_check(check_id, 1, output, "")
    assert result and result["check_id"] == check_id and result["repairable"]
    for source, rc in (("doc_check", 1), (check_id, 2)):
        failure = cpf._record_check(source, rc, output, "")
        assert failure and not failure["repairable"]


@pytest.mark.parametrize("blocker", [
    "=== mystery checker (1 BLOCKING) ===", "FATAL: another check failed", "PermissionError: access denied",
    "COMMIT BLOCKED: gitleaks found secret-shaped content in the staged set.",
])
def test_known_staged_header_never_masks_an_unrelated_stop(blocker):
    output = "=== plain append with no lock (1 BLOCKING) ===\nsrc/log.py:2\n"
    assert not cpf.classify_commit_failure(output, blocker)["repairable"]
    failure = cpf._record_check("check_shared_append", 1, output, blocker)
    assert failure and not failure["repairable"]


@pytest.mark.parametrize("header", [
    "plain append with no lock (0 BLOCKING)", "quoted plain append with no lock (1 BLOCKING)",
    "plain append with no lock (1 WARNING)", "plain append with no lock (1 BLOCKING, staged)",
])
def test_near_miss_staged_header_is_not_a_repair_signal(header):
    result = cpf._record_check("check_shared_append", 1, f"=== {header} ===", "")
    assert result and result["check_id"] == "unknown" and not result["repairable"]


@pytest.mark.parametrize("check_id,sample", [
    ("gitleaks", "COMMIT BLOCKED: gitleaks found secret-shaped content in the staged set."),
    ("pydantic-settings-env-parity", "app/ os.getenv + BaseSettings ↔ fastapi-startup.sh env parity.........Failed"),
    ("no_verify_refused", "refused: --no-verify is forbidden"),
    ("restricted_path", "refused: staged path hits restricted or secret path policy"),
    ("merge_conflict", "error: Committing is not possible because you have unmerged files."),
    ("index_lock", "fatal: Unable to create '/repo/.git/index.lock': File exists."),
    ("missing_worktree", "fatal: not a git repository (or any of the parent directories): .git"),
    ("missing_checker_or_tool_crash", "Traceback (most recent call last):\nModuleNotFoundError: No module named 'yaml'"),
    ("missing_evidence", "   \n\t  "),
    ("unknown", "something unexpected happened with no known hook signature"),
])
def test_fail_closed_hard_stop_inventory(check_id, sample):
    res = cpf.classify_commit_failure("", sample)
    assert res["check_id"] == check_id
    assert res["repairable"] is False
    assert res["halt_tag"].startswith(f"[{check_id}] ")


def test_unrecognized_blocking_line_alongside_repairable_fails_closed():
    out = "COMMIT BLOCKED: ruff found errors\nCOMMIT BLOCKED: custom_unmapped_gate rejected commit\n"
    res = cpf.classify_commit_failure(out, "")
    assert res["check_id"] == "unknown"
    assert res["repairable"] is False
    assert res["unrecognized_blocking_lines"]

    # Incidental mention of a known checker inside an unknown gate must NOT become repairable.
    incidental = "COMMIT BLOCKED: custom_security_gate rejected check_types configuration\n"
    res_inc = cpf.classify_commit_failure(incidental, "")
    assert res_inc["check_id"] == "unknown"
    assert res_inc["repairable"] is False
    assert res_inc["repairable_checks"] == []
    assert res_inc["unrecognized_blocking_lines"]

    # Hyphenated custom checker name must NOT match check_types boundary.
    hyphen = "COMMIT BLOCKED: check_types-custom rejected configuration\n"
    res_hyp = cpf.classify_commit_failure(hyphen, "")
    assert res_hyp["check_id"] == "unknown"
    assert res_hyp["repairable"] is False
    assert res_hyp["repairable_checks"] == []
    assert res_hyp["unrecognized_blocking_lines"]


def test_unknown_pytest_failure_beats_repairable_ruff():
    mixed = (
        "COMMIT BLOCKED: ruff found errors\n"
        "FAILED scripts/test_unknown_security_guard.py::test_policy\n"
    )
    res = cpf.classify_commit_failure(mixed, "")
    assert res["check_id"] == "unknown"
    assert res["repairable"] is False
    assert res["unrecognized_blocking_lines"]

    collect = (
        "COMMIT BLOCKED: ruff found errors\n"
        "ERROR collecting scripts/test_unknown_security_guard.py\n"
    )
    res_col = cpf.classify_commit_failure(collect, "")
    assert res_col["check_id"] == "unknown"
    assert res_col["repairable"] is False

    err_plain = (
        "COMMIT BLOCKED: ruff found errors\n"
        "ERROR scripts/test_unknown_security_guard.py - policy unavailable\n"
    )
    res_err_plain = cpf.classify_commit_failure(err_plain, "")
    assert res_err_plain["check_id"] == "unknown"
    assert res_err_plain["repairable"] is False
    assert res_err_plain["unrecognized_blocking_lines"]

    err_rt = (
        "COMMIT BLOCKED: ruff found errors\n"
        "ERROR scripts/test_unknown_security_guard.py - RuntimeError: policy unavailable\n"
    )
    res_err_rt = cpf.classify_commit_failure(err_rt, "")
    assert res_err_rt["check_id"] == "missing_checker_or_tool_crash"
    assert res_err_rt["repairable"] is False

    known_assert = (
        "E   AssertionError: registry entry missing\n"
        "FAILED scripts/test_fail_closed_guards.py::test_registry_covers_decision_entry_points\n"
    )
    res_known = cpf.classify_commit_failure(known_assert, "")
    assert res_known["check_id"] == "test_fail_closed_guards"
    assert res_known["repairable"] is True
    assert res_known["unrecognized_blocking_lines"] == []


def test_hard_stop_precedence_orders_gitleaks_above_other_hard_stops():
    mixed = (
        "fatal: Unable to create '/repo/.git/index.lock': File exists.\n"
        "Traceback (most recent call last):\nRuntimeError: boom\n"
        "COMMIT BLOCKED: gitleaks found secret-shaped content\n"
    )
    res = cpf.classify_commit_failure(mixed, "")
    assert res["check_id"] == "gitleaks"
    assert res["repairable"] is False
    assert res["hard_stops"][0] == "gitleaks"


def test_preflight_covers_repository_hook_blockers(tmp_path):
    """Staged preflight runs conditional checks without dirtying index and separates crash vs violation."""
    repo = _init_repo(tmp_path)
    (repo / "scripts" / "quality").mkdir(parents=True)
    # Minimal passing check_file_sizes + a conditional doc_check that fails cleanly (exit 1).
    (repo / "scripts" / "quality" / "check_file_sizes.py").write_text(
        "import sys\nsys.exit(0)\n", encoding="utf-8",
    )
    (repo / "scripts" / "doc_check.py").write_text(
        "import sys\nprint('doc_check: missing path', file=sys.stderr)\nsys.exit(1)\n",
        encoding="utf-8",
    )
    (repo / "scripts" / "render-codex-instructions.py").write_text(
        "import sys\nprint('Codex render is stale', file=sys.stderr)\nsys.exit(1)\n",
        encoding="utf-8",
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "add mock checkers")

    # 1. Conditional violation: changing a markdown doc triggers doc_check (not render-codex-instructions).
    (repo / "notes.md").write_text("draft\n", encoding="utf-8")
    head_before = _git(repo, "rev-parse", "HEAD").stdout.strip()
    staged_before = _git(repo, "diff", "--cached", "--name-only").stdout.strip()

    res_viol = cpf.run_staged_preflight(repo, ["notes.md"])
    assert res_viol["ok"] is False
    assert res_viol["check_id"] == "doc_check"
    assert res_viol["repairable"] is True
    assert "doc_check" in res_viol["checks_run"]
    assert "render-codex-instructions" not in res_viol["checks_run"]
    # Real git index and HEAD must remain untouched.
    assert _git(repo, "rev-parse", "HEAD").stdout.strip() == head_before
    assert _git(repo, "diff", "--cached", "--name-only").stdout.strip() == staged_before

    # 2. Tool crash (traceback / exit 2) must fail CLOSED as missing_checker_or_tool_crash.
    (repo / "scripts" / "doc_check.py").write_text(
        "raise RuntimeError('checker crashed')\n", encoding="utf-8",
    )
    res_crash = cpf.run_staged_preflight(repo, ["notes.md"])
    assert res_crash["ok"] is False
    assert res_crash["check_id"] == "missing_checker_or_tool_crash"
    assert res_crash["repairable"] is False

    # 3. Missing tracked ratchet script on disk must fail CLOSED as missing_checker_or_tool_crash.
    (repo / "scripts" / "quality" / "check_complexity.py").write_text("import sys\nsys.exit(0)\n", encoding="utf-8")
    _git(repo, "add", "scripts/quality/check_complexity.py")
    _git(repo, "commit", "-qm", "track check_complexity")
    (repo / "scripts" / "quality" / "check_complexity.py").unlink()
    (repo / "scripts" / "doc_check.py").write_text("import sys\nsys.exit(0)\n", encoding="utf-8")

    res_missing = cpf.run_staged_preflight(repo, ["notes.md"])
    assert res_missing["ok"] is False
    assert res_missing["check_id"] == "missing_checker_or_tool_crash"
    assert res_missing["repairable"] is False

    # 4. Missing tracked check_file_sizes.py must NOT disable the rest of the quality inventory.
    (repo / "scripts" / "quality" / "check_file_sizes.py").unlink()
    res_missing_sizes = cpf.run_staged_preflight(repo, ["notes.md"])
    assert res_missing_sizes["ok"] is False
    assert res_missing_sizes["check_id"] == "missing_checker_or_tool_crash"
    assert res_missing_sizes["repairable"] is False
    assert "check_file_sizes" in res_missing_sizes["checks_run"]
    assert "check_complexity" in res_missing_sizes["checks_run"]


def test_preflight_exit_one_requires_recognized_violation(tmp_path):
    """Exit code 1 without a recognized violation (or with crash/empty output) must fail closed."""
    repo = _init_repo(tmp_path)
    (repo / "scripts" / "quality").mkdir(parents=True)
    (repo / "notes.md").write_text("draft\n", encoding="utf-8")

    # 1. PermissionError with exit 1 -> missing_checker_or_tool_crash
    (repo / "scripts" / "doc_check.py").write_text(
        "import sys\nprint('PermissionError: access denied', file=sys.stderr)\nsys.exit(1)\n",
        encoding="utf-8",
    )
    res_perm = cpf.run_staged_preflight(repo, ["notes.md"])
    assert res_perm["ok"] is False
    assert res_perm["check_id"] == "missing_checker_or_tool_crash"
    assert res_perm["repairable"] is False

    # 2. Empty output with exit 1 -> missing_evidence
    (repo / "scripts" / "doc_check.py").write_text("import sys\nsys.exit(1)\n", encoding="utf-8")
    res_empty = cpf.run_staged_preflight(repo, ["notes.md"])
    assert res_empty["ok"] is False
    assert res_empty["check_id"] == "missing_evidence"
    assert res_empty["repairable"] is False

    # 3. Opaque unrecognized text, generic FAIL, or another checker's name with exit 1 -> unknown (fail closed)
    for bad_msg in (
        "opaque internal failure",
        "configuration does not exist",
        "FAIL: generic unrelated output",
        "COMMIT BLOCKED: ruff found errors in staged content",
    ):
        (repo / "scripts" / "doc_check.py").write_text(
            f"import sys\nprint({bad_msg!r}, file=sys.stderr)\nsys.exit(1)\n",
            encoding="utf-8",
        )
        res_opaque = cpf.run_staged_preflight(repo, ["notes.md"])
        assert res_opaque["ok"] is False
        assert res_opaque["check_id"] == "unknown"
        assert res_opaque["repairable"] is False

    # 4. check_types exiting 2 (usage/crash) and missing tracked check_types.py -> fail closed
    (repo / "scripts" / "doc_check.py").write_text("import sys\nsys.exit(0)\n", encoding="utf-8")
    (repo / "scripts" / "quality" / "check_types.py").write_text(
        "import sys\nprint('usage error', file=sys.stderr)\nsys.exit(2)\n", encoding="utf-8",
    )
    (repo / "mod.py").write_text("x = 1\n", encoding="utf-8")
    _git(repo, "add", "scripts/quality/check_types.py")
    _git(repo, "commit", "-qm", "track check_types")

    res_ct2 = cpf.run_staged_preflight(repo, ["mod.py"])
    assert res_ct2["ok"] is False
    assert res_ct2["check_id"] == "missing_checker_or_tool_crash"
    assert res_ct2["repairable"] is False

    (repo / "scripts" / "quality" / "check_types.py").unlink()
    res_ct_missing = cpf.run_staged_preflight(repo, ["mod.py"])
    assert res_ct_missing["ok"] is False
    assert res_ct_missing["check_id"] == "missing_checker_or_tool_crash"
    assert res_ct_missing["repairable"] is False


def test_preflight_git_status_failure_fails_closed(tmp_path, monkeypatch):
    """If git status fails during automatic discovery, preflight must fail closed (never ok=True)."""
    repo = _init_repo(tmp_path)
    orig_run = cpf._run_cmd

    def _fake_run(argv, cwd, *, env=None, timeout=120):
        if "status" in argv:
            return 128, "", "fatal: Unable to create '/repo/.git/index.lock': File exists."
        return orig_run(argv, cwd, env=env, timeout=timeout)

    monkeypatch.setattr(cpf, "_run_cmd", _fake_run)
    res = cpf.run_staged_preflight(repo)
    assert res["ok"] is False
    assert res["check_id"] == "index_lock"
    assert res["repairable"] is False


def test_preflight_preserves_real_index_bytes_and_head(tmp_path):
    """Automatic discovery + conditional checker trying to git add must not alter real .git/index or HEAD."""
    repo = _init_repo(tmp_path)
    (repo / "scripts").mkdir(parents=True)
    (repo / "intruder.txt").write_text("should not enter real index\n", encoding="utf-8")
    (repo / "scripts" / "doc_check.py").write_text(
        "import subprocess, sys\n"
        "subprocess.run(['git', 'add', 'intruder.txt'], check=True)\n"
        "sys.exit(0)\n",
        encoding="utf-8",
    )
    _git(repo, "add", "scripts/doc_check.py")
    _git(repo, "commit", "-qm", "add staging doc_check")

    (repo / "notes.md").write_text("changed\n", encoding="utf-8")
    idx_path = repo / ".git" / "index"
    idx_bytes_before = idx_path.read_bytes()
    head_before = _git(repo, "rev-parse", "HEAD").stdout.strip()

    res = cpf.run_staged_preflight(repo)
    assert res["ok"] is True
    assert "doc_check" in res["checks_run"]
    assert idx_path.read_bytes() == idx_bytes_before
    assert _git(repo, "rev-parse", "HEAD").stdout.strip() == head_before


def test_a_tracked_file_in_an_ignored_folder_does_not_stop_the_preflight(tmp_path):
    """`.gitignore` said `models/`, and the session changed a tracked file there (example-project s18)."""
    repo = _init_repo(tmp_path)
    (repo / ".gitignore").write_text("models/\n", encoding="utf-8")
    (repo / "app/models").mkdir(parents=True)
    for name in ("a.txt", "gone.txt"):
        (repo / "app/models" / name).write_text("one\n", encoding="utf-8")
    _git(repo, "add", "-f", ".gitignore", "app")
    _git(repo, "commit", "-qm", "models")
    (repo / "app/models/a.txt").write_text("two\n", encoding="utf-8")
    (repo / "app/models/gone.txt").unlink()
    (repo / "new.txt").write_text("new\n", encoding="utf-8")
    paths, _ = cpf._discover_changed_paths(repo)
    assert paths
    env, err = cpf._prepare_temp_index(repo, paths, tmp_path / "idx")
    assert env, err
    staged = subprocess.run(["git", "diff", "--cached", "--name-status"], cwd=repo, env=env,
                            capture_output=True, text=True, check=True).stdout.splitlines()
    assert staged == ["M\tapp/models/a.txt", "D\tapp/models/gone.txt", "A\tnew.txt"]
    # Control: a NEW ignored file that a caller names is still refused.
    (repo / "app/models/b.txt").write_text("x\n", encoding="utf-8")
    assert cpf._prepare_temp_index(repo, ["app/models/b.txt"], tmp_path / "idx2")[0] is None


def test_expect_mismatch_preserves_earlier_gitleaks():
    """Hard stops in stdout/stderr beat expect_mismatch, and expect_mismatch redacts extra secret patterns."""
    fake_glpat = "glpat-" + "demo12345678"
    res_hard = cpf.classify_step_failure(
        "commit",
        stdout=f"COMMIT BLOCKED: gitleaks found secret {fake_glpat}",
        stderr="",
        expect_miss="expected commit hash",
    )
    assert res_hard["check_id"] == "gitleaks"
    assert res_hard["repairable"] is False
    assert fake_glpat not in res_hard["halt_tag"]
    assert "REDACTED" in res_hard["halt_tag"]

    fake_sk = "sk-" + "demo1234567890abcd"
    fake_xox = "xoxb-" + "1234567890-demo"
    fake_akia = "AKIA" + "DEMO12345678"
    res_exp = cpf.classify_step_failure(
        "verify",
        stdout=f"ok {fake_glpat} {fake_sk} {fake_xox} {fake_akia}",
        stderr="",
        expect_miss="expected marker",
    )
    assert res_exp["check_id"] == "expect_mismatch"
    assert res_exp["repairable"] is False
    for secret in (fake_glpat, fake_sk, fake_xox, fake_akia):
        assert secret not in res_exp["stderr_excerpt"]


def test_preflight_result_contains_no_raw_credentials(tmp_path, monkeypatch):
    """Preflight passes --redact to gitleaks and never returns raw unredacted streams in failures."""
    repo = _init_repo(tmp_path)
    (repo / "notes.md").write_text("draft\n", encoding="utf-8")
    fake_glpat = "glpat-" + "demo98765432"
    fake_gho = "gho_" + "demo1234567890"
    fake_pat = "github_pat_" + "demo1234567890"
    seen_gitleaks_argv: list[list[str]] = []
    orig_run = cpf._run_cmd

    def _fake_run(argv, cwd, *, env=None, timeout=120):
        if argv and argv[0] == "gitleaks":
            seen_gitleaks_argv.append(list(argv))
            return 1, f"leaks found: 1 {fake_glpat} {fake_gho} {fake_pat}", ""
        return orig_run(argv, cwd, env=env, timeout=timeout)

    monkeypatch.setattr(cpf.shutil, "which", lambda name: "/usr/bin/gitleaks" if name == "gitleaks" else None)
    monkeypatch.setattr(cpf, "_run_cmd", _fake_run)

    res = cpf.run_staged_preflight(repo, ["notes.md"])
    assert res["ok"] is False
    assert res["check_id"] == "gitleaks"
    assert res["repairable"] is False
    assert seen_gitleaks_argv and "--redact" in seen_gitleaks_argv[0]
    for fail in res["failures"]:
        assert "stdout" not in fail and "stderr" not in fail
    serialized = json.dumps(res)
    for secret in (fake_glpat, fake_gho, fake_pat):
        assert secret not in serialized


def test_preflight_preserves_dotfiles_and_rejects_traversal(tmp_path):
    """Leading dotfile paths stay intact; absolute paths and parent traversal fail closed."""
    repo = _init_repo(tmp_path)
    wf_dir = repo / ".github" / "workflows"
    wf_dir.mkdir(parents=True)
    (wf_dir / "ci.yml").write_text("name: ci\n", encoding="utf-8")

    res_dot = cpf.run_staged_preflight(repo, ["./.github/workflows/ci.yml"])
    assert res_dot["ok"] is True
    assert res_dot["checked_paths"] == [".github/workflows/ci.yml"]

    for bad in ("../outside.py", "a/../../outside.py", "/etc/passwd", ".//etc/passwd", " ", ""):
        res_bad = cpf.run_staged_preflight(repo, [bad])
        assert res_bad["ok"] is False
        assert res_bad["check_id"] == "restricted_path"
        assert res_bad["repairable"] is False

    # Real filenames with leading whitespace must be preserved verbatim (not .strip()'d).
    (repo / " module.py").write_text("x = 1\n", encoding="utf-8")
    norm_ws, err_ws = cpf._normalize_paths([" module.py"])
    assert err_ws == ""
    assert norm_ws == [" module.py"]
    res_ws = cpf.run_staged_preflight(repo, [" module.py"])
    assert res_ws["ok"] is True
    assert res_ws["checked_paths"] == [" module.py"]


def test_preflight_missing_worktree_fails_closed(tmp_path):
    res = cpf.run_staged_preflight(tmp_path / "does-not-exist", ["a.py"])
    assert res["ok"] is False
    assert res["check_id"] == "missing_worktree"
    assert res["repairable"] is False


def test_exited_two_missing_script_and_lowercase_failed_fail_closed():
    """Exit >= 2, missing script errors, and lowercase '<guard> failed' must never classify repairable=True."""
    res_ex2 = cpf.classify_commit_failure("", "COMMIT BLOCKED: check_types.py exited 2\n")
    assert res_ex2["check_id"] == "missing_checker_or_tool_crash"
    assert res_ex2["repairable"] is False

    res_enoent = cpf.classify_commit_failure(
        "COMMIT BLOCKED: ruff found errors\n",
        "python3: can't open file 'scripts/doc_check.py': [Errno 2] No such file or directory\n",
    )
    assert res_enoent["check_id"] == "missing_checker_or_tool_crash"
    assert res_enoent["repairable"] is False

    res_lower = cpf.classify_commit_failure(
        "COMMIT BLOCKED: ruff found errors\ncustom_guard failed\n", "",
    )
    assert res_lower["check_id"] == "unknown"
    assert res_lower["repairable"] is False
    assert res_lower["unrecognized_blocking_lines"]


def test_multiline_pem_body_and_npm_token_redacted():
    """Multi-line PEM private key body lines and npm_ tokens must be completely redacted."""
    pem_hdr = "-----BEGIN " + "RSA PRIVATE KEY-----"
    pem_body = "DEMOKEYBODYLINEONE1234567890"
    pem_ftr = "-----END " + "RSA PRIVATE KEY-----"
    pem_block = f"{pem_hdr}\n{pem_body}\n{pem_ftr}"
    fake_npm = "npm_" + "demoTokenValue12345678"

    redacted = cpf._redact_full(f"prefix {pem_block} middle {fake_npm} suffix")
    assert pem_body not in redacted
    assert fake_npm not in redacted
    assert "[REDACTED_PRIVATE_KEY]" in redacted
    assert "npm_***REDACTED***" in redacted

    res_step = cpf.classify_step_failure(
        "verify", stdout=f"output {pem_block} {fake_npm}", stderr="", expect_miss="expected marker",
    )
    assert pem_body not in res_step["stderr_excerpt"]
    assert fake_npm not in res_step["stderr_excerpt"]

    # Full-stream redaction BEFORE line splitting: PEM body never leaks into classify_commit_failure.
    for payload in (
        pem_block,
        f"{pem_hdr}\n{pem_body}\n",
        f"COMMIT BLOCKED: gitleaks found leak\n{pem_block}\n",
        f"{pem_hdr}\nERROR: {pem_body}\n{pem_ftr}\n",
    ):
        res_pem = cpf.classify_commit_failure(payload, "")
        assert res_pem["repairable"] is False
        assert pem_body not in res_pem["excerpt"]
        assert pem_body not in res_pem["halt_tag"]
        assert all(pem_body not in ln for ln in res_pem["unrecognized_blocking_lines"])


def test_google_api_key_and_unknown_prefix_redacted():
    """AIza... keys, generic key=value high-entropy tokens, and unknown prefixes on gitleaks lines redact."""
    fake_aiza = "AIza" + "DemoKeyBody1234567890abcd"
    fake_unk = "customtok_" + "Demo1234567890abcd"
    fake_kv = "z9K4mP2xQ8vL1nR7tW5yB3cF6hJ0"

    res_aiza = cpf.classify_commit_failure("", f"ERROR: unexpected {fake_aiza} in output\n")
    assert fake_aiza not in res_aiza["halt_tag"]
    assert "AIza***REDACTED***" in res_aiza["halt_tag"]

    res_unk = cpf.classify_commit_failure(f"COMMIT BLOCKED: gitleaks blocked {fake_unk} in app.py\n", "")
    assert res_unk["check_id"] == "gitleaks"
    assert res_unk["repairable"] is False
    assert fake_unk not in res_unk["halt_tag"]
    assert "***REDACTED***" in res_unk["halt_tag"]

    res_kv = cpf.classify_commit_failure("", f"COMMIT BLOCKED: custom_gate CUSTOM_VENDOR_VAL={fake_kv}\n")
    assert fake_kv not in res_kv["halt_tag"]
    assert "CUSTOM_VENDOR_VAL=***REDACTED***" in res_kv["halt_tag"]


def test_broadened_crash_signals_and_colon_failed_guard():
    """Exit status >= 2, signal kills, and '<guard>: failed' alongside ruff all fail closed."""
    for crash_line in (
        "hook exited with status 2",
        "checker killed by signal 9",
        "worker terminated by SIGKILL",
        "tool exit code 127",
    ):
        res = cpf.classify_commit_failure("COMMIT BLOCKED: ruff found errors\n", f"{crash_line}\n")
        assert res["check_id"] == "missing_checker_or_tool_crash", crash_line
        assert res["repairable"] is False

    # Case-sensitive SIG[A-Z]+ must not falsely match lowercase words like "significant".
    res_sig_word = cpf.classify_commit_failure("", "COMMIT BLOCKED: ruff found significant issues\n")
    assert res_sig_word["check_id"] == "ruff"
    assert res_sig_word["repairable"] is True

    for guard_line in ("custom_guard: failed", "scripts/custom_guard.sh: FAILED"):
        res_g = cpf.classify_commit_failure(f"COMMIT BLOCKED: ruff found errors\n{guard_line}\n", "")
        assert res_g["check_id"] == "unknown", guard_line
        assert res_g["repairable"] is False
        assert res_g["unrecognized_blocking_lines"]


def test_preflight_tracked_missing_conditional_checkers_fail_closed(tmp_path):
    """Tracked-but-missing doc_check.py, verify-routing.sh, and render-codex-instructions.py fail closed."""
    repo = _init_repo(tmp_path)
    (repo / "scripts").mkdir(parents=True)
    (repo / "scripts" / "doc_check.py").write_text("import sys\nsys.exit(0)\n", encoding="utf-8")
    (repo / "scripts" / "verify-routing.sh").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (repo / "scripts" / "render-codex-instructions.py").write_text("import sys\nsys.exit(0)\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "track conditional checkers")

    # 1. Missing tracked doc_check.py with notes.md
    (repo / "notes.md").write_text("draft\n", encoding="utf-8")
    (repo / "scripts" / "doc_check.py").unlink()
    res_doc = cpf.run_staged_preflight(repo, ["notes.md"])
    assert res_doc["ok"] is False
    assert res_doc["repairable"] is False
    assert res_doc["check_id"] == "missing_checker_or_tool_crash"
    assert "doc_check" in res_doc["checks_run"]

    # 2. Restore doc_check.py; remove verify-routing.sh
    (repo / "scripts" / "doc_check.py").write_text("import sys\nsys.exit(0)\n", encoding="utf-8")
    (repo / "scripts" / "verify-routing.sh").unlink()
    res_vr = cpf.run_staged_preflight(repo, ["notes.md"])
    assert res_vr["ok"] is False
    assert res_vr["repairable"] is False
    assert res_vr["check_id"] == "missing_checker_or_tool_crash"
    assert "verify-routing" in res_vr["checks_run"]

    # 3. Restore verify-routing.sh; remove render-codex-instructions.py with CLAUDE.md
    (repo / "scripts" / "verify-routing.sh").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (repo / "scripts" / "render-codex-instructions.py").unlink()
    (repo / "CLAUDE.md").write_text("updated\n", encoding="utf-8")
    res_rc = cpf.run_staged_preflight(repo, ["CLAUDE.md"])
    assert res_rc["ok"] is False
    assert res_rc["repairable"] is False
    assert res_rc["check_id"] == "missing_checker_or_tool_crash"
    assert "render-codex-instructions" in res_rc["checks_run"]


def test_raw_scan_precedes_pem_and_expanding_redaction():
    """Unterminated PEM and expanding secret redactions must never hide an index.lock hard stop."""
    pem_hdr = "-----BEGIN " + "RSA PRIVATE KEY-----"
    pem_body = "DEMOKEYBODYLINEONE1234567890"
    unterminated = f"{pem_hdr}\n{pem_body}\nfatal: Unable to create '/repo/.git/index.lock': File exists.\n"
    res_pem = cpf.classify_commit_failure(unterminated, "")
    assert res_pem["check_id"] == "index_lock"
    assert res_pem["repairable"] is False
    assert pem_body not in res_pem["excerpt"]
    assert pem_body not in res_pem["halt_tag"]

    # Many short tokens that expand when replaced with ***REDACTED*** must not push out early index.lock.
    expanding = "token=abc\n" * 600
    huge = f"fatal: Unable to create '/repo/.git/index.lock': File exists.\n{expanding}COMMIT BLOCKED: ruff found errors\n"
    res_huge = cpf.classify_commit_failure(huge, "")
    assert res_huge["check_id"] == "index_lock"
    assert res_huge["repairable"] is False
    assert "index.lock" in res_huge["excerpt"]


def test_exit_without_ed_permission_denied_fail_and_blocked_lines():
    """'exit 2', 'Permission denied', 'FAIL ...', and '<guard>: blocked' all fail closed."""
    for crash in ("tool exit 2", "bash: ./scripts/check.sh: Permission denied"):
        res = cpf.classify_commit_failure("COMMIT BLOCKED: ruff found errors\n", f"{crash}\n")
        assert res["check_id"] == "missing_checker_or_tool_crash", crash
        assert res["repairable"] is False

    for unk in ("FAIL custom_policy_check", "custom_guard: blocked by policy"):
        res = cpf.classify_commit_failure(f"COMMIT BLOCKED: ruff found errors\n{unk}\n", "")
        assert res["check_id"] == "unknown", unk
        assert res["repairable"] is False
        assert res["unrecognized_blocking_lines"]


def test_basic_auth_and_alpha_mixed_case_secret_redacted():
    """Authorization headers (any scheme) and >=20-char mixed-case alpha tokens on secret lines redact."""
    fake_basic = "dXNlcjpkZW1vcGFzc3dvcmQ="
    fake_token_40 = "demo" + "1234567890" * 3 + "abcdef"
    assert len(fake_token_40) == 40
    fake_alpha = "AlphaOnlyMixedCaseDemoSecret"
    for scheme, val in (("Basic", fake_basic), ("Token", fake_token_40), ("Bearer", fake_token_40), ("ApiKey", fake_token_40)):
        res_auth = cpf.classify_commit_failure("", f"ERROR: Authorization: {scheme} {val}\n")
        assert val not in res_auth["halt_tag"], scheme
        assert "Authorization: [REDACTED]" in res_auth["halt_tag"], scheme

    res_a = cpf.classify_commit_failure(f"COMMIT BLOCKED: gitleaks found secret {fake_alpha}\n", "")
    assert res_a["check_id"] == "gitleaks"
    assert fake_alpha not in res_a["halt_tag"]
    assert "***REDACTED***" in res_a["halt_tag"]


def test_preflight_tracked_missing_conditional_test_scripts_fail_closed(tmp_path):
    """Missing tracked conditional test/mod scripts fail closed when their trigger matches."""
    repo = _init_repo(tmp_path)
    (repo / "skills" / "plan-execute" / "scripts").mkdir(parents=True)
    (repo / "skills" / "worth-adopting" / "scripts").mkdir(parents=True)
    (repo / "scripts").mkdir(parents=True)
    (repo / "mods" / "demo").mkdir(parents=True)
    (repo / "docs" / "worth-adopting" / "ledger").mkdir(parents=True)
    for rel in (
        "skills/plan-execute/scripts/test_safe_json_adoption.py",
        "scripts/check_mods.py",
        "skills/worth-adopting/scripts/test_wa_ledger.py",
    ):
        (repo / rel).write_text("import sys\nsys.exit(0)\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "track conditional test scripts")

    for rel, trigger, expected in (
        ("skills/plan-execute/scripts/test_safe_json_adoption.py", "app.py", "test_safe_json_adoption"),
        ("scripts/check_mods.py", "mods/demo/a.txt", "check_mods"),
        ("skills/worth-adopting/scripts/test_wa_ledger.py", "docs/worth-adopting/ledger/x.md", "test_wa_ledger"),
    ):
        (repo / trigger).write_text("x\n", encoding="utf-8")
        (repo / rel).unlink()
        res = cpf.run_staged_preflight(repo, [trigger])
        assert res["ok"] is False and res["repairable"] is False, expected
        assert res["check_id"] == "missing_checker_or_tool_crash", expected
        assert expected in res["checks_run"]
        (repo / rel).write_text("import sys\nsys.exit(0)\n", encoding="utf-8")


def test_step_failure_non_repairable_exit_codes_and_timeout():
    """Any rc not in (0, 1) or timed_out=True always classifies as missing_checker_or_tool_crash."""
    for rc, timed_out in ((-9, False), (2, False), (124, False), (0, True)):
        res = cpf.classify_step_failure(
            "commit", stdout="COMMIT BLOCKED: ruff found errors\n", returncode=rc, timed_out=timed_out,
        )
        assert res["check_id"] == "missing_checker_or_tool_crash", (rc, timed_out)
        assert res["repairable"] is False
        assert res["halt_tag"].startswith("[missing_checker_or_tool_crash] ")


def test_class_level_crash_not_found_and_unknown_guard_verbs():
    """Exit code variants, missing checker 'not found', and unknown guard verbs all fail closed."""
    for crash in (
        "- exit code: 2",
        "tool exit=2",
        "hook exited with status 2",
        "COMMIT BLOCKED: check_types.py: not found",
        "ERROR: ruff not found; cannot check complexity.",
        "check_types: ty not found (pip install -r requirements-ci.txt)",
    ):
        res = cpf.classify_commit_failure("COMMIT BLOCKED: ruff found errors\n", f"{crash}\n")
        assert res["check_id"] == "missing_checker_or_tool_crash", crash
        assert res["repairable"] is False

    # doc_check flag failure ("— not found in ...") remains repairable.
    doc_out = (
        "COMMIT BLOCKED: doc_check — an operating doc names a path that does not exist\n"
        "  CLAUDE.md:42  flag `--stale`  — not found in scripts/foo.py\n"
    )
    res_doc = cpf.classify_commit_failure("", doc_out)
    assert res_doc["check_id"] == "doc_check"
    assert res_doc["repairable"] is True

    for guard in (
        "custom_guard blocked",
        "custom_guard: rejected commit",
        "custom_guard: error",
        "custom_guard: denied",
    ):
        res_u = cpf.classify_commit_failure(f"COMMIT BLOCKED: ruff found errors\n{guard}\n", "")
        assert res_u["check_id"] == "unknown", guard
        assert res_u["repairable"] is False
        assert res_u["unrecognized_blocking_lines"]
