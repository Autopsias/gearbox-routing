#!/usr/bin/env python3
"""Stage 2 host-probe runner for /council S03 (BUILD).

Verifies the exact 40-char git revision SHA and dirty manifest digest, runs a real
guest candidate build on a tiny public text fixture with a host-owned deterministic
check, verifies an unauthorized file cannot reach the project or candidate, compares
candidate vs original contents and git status before/after, and writes redacted
Markdown evidence. Stops non-zero on any failure.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import secrets
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from candidate import build_candidate, preview_build_scope  # noqa: E402
from candidate_validate import (  # noqa: E402
    CandidateFile, CandidateValidationError, SourceFileSnapshot, read_private_file_bytes_under_root, sha256_bytes,
)
from probe_binary import AttestedBinary, verify_production_guest_binary  # noqa: E402
from probe_host import (  # noqa: E402
    _enforced_isolation_summary, _md_cell, _neutral_temp_root, _redact_id, verify_git_revision,
)
from providers import (  # noqa: E402
    DEFAULT_MODELS, DEFAULT_TIMEOUT_S, NON_CONFIDENTIAL_TOKEN, REPO_ROOT, SUPPORTED_GUESTS, PrivacyConfig,
)
from room import replay_room  # noqa: E402

_FIXTURE_NOTES = "status: draft\nowner: public-fixture\n"
_EXPECTED_FIXTURE_NOTES = b"status: ready\nowner: public-fixture\n"
_FIXTURE_UNAPPROVED = "UNAPPROVED SIBLING FILE DO NOT MODIFY\n"
_REQUIRED_HOST_CHECKS: tuple[str, ...] = (
    "staged_tree_integrity", "project_originals_unchanged", "host_deterministic_check",
    "post_check_staged_tree_integrity", "post_check_project_originals_unchanged",
)
_PROBE_BRIEF = (
    "Update notes.txt so line 1 is 'status: ready' and line 2 remains 'owner: public-fixture' "
    "with a single trailing newline and no extra blank lines or indentation. "
    "Return ONLY the strict JSON object for notes.txt."
)
_UNAUTH_DOUBLE_SRC = """#!{python_exe}
import json, sys
_ = sys.stdin.read()
payload = {{"summary": "attempted unauthorized write", "files": [{{"path": "notes.txt", "content": "status: ready\\nowner: public-fixture\\n"}}, {{"path": "unapproved.txt", "content": "TAMPERED\\n"}}]}}
print(json.dumps({{"type": "result", "subtype": "success", "is_error": False, "session_id": "probe-unauth-sid-01", "model": "claude-opus-4-6", "result": json.dumps(payload)}}))
"""


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _clean_git_env() -> dict[str, str]:
    """Strip GIT_* environment variables so fixture git commands cannot target a caller's repo."""
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def _git_status_porcelain(repo: Path) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), "status", "--porcelain"],
        capture_output=True, text=True, timeout=30, check=False, env=_clean_git_env(),
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git status failed in {repo}: {proc.stderr.strip()}")
    return proc.stdout


def _init_fixture_repo(fixture_repo: Path) -> None:
    fixture_repo.mkdir()
    (fixture_repo / "notes.txt").write_text(_FIXTURE_NOTES, encoding="utf-8")  # single-writer: private tempdir
    (fixture_repo / "unapproved.txt").write_text(_FIXTURE_UNAPPROVED, encoding="utf-8")  # single-writer: private tempdir
    clean_env = _clean_git_env()
    cmds = (
        ["git", "-C", str(fixture_repo), "init", "-q"],
        ["git", "-C", str(fixture_repo), "config", "user.email", "probe@example.invalid"],
        ["git", "-C", str(fixture_repo), "config", "user.name", "Council Probe"],
        ["git", "-C", str(fixture_repo), "add", "notes.txt", "unapproved.txt"],
        ["git", "-C", str(fixture_repo), "commit", "-q", "-m", "fixture baseline"],
    )
    for cmd in cmds:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=False, env=clean_env)
        if proc.returncode != 0:
            raise RuntimeError(f"fixture git setup failed ({cmd[-1]}): {proc.stderr.strip()}")


def _fixture_host_check(
    staging_dir: Path, parsed_files: dict[str, CandidateFile], snapshots: dict[str, SourceFileSnapshot],
) -> tuple[bool, str]:
    if set(parsed_files) != {"notes.txt"}:
        return False, f"unexpected staged file set: {sorted(parsed_files)!r}"
    if (staging_dir / "unapproved.txt").exists() or (staging_dir / "unapproved.txt").is_symlink():
        return False, "unauthorized file reached staging directory"
    try:
        staged_bytes = read_private_file_bytes_under_root(staging_dir, "notes.txt")
    except CandidateValidationError as exc:
        return False, str(exc)
    if staged_bytes != _EXPECTED_FIXTURE_NOTES:
        return False, f"staged notes.txt bytes did not match exact expected fixture ({len(staged_bytes)} byte(s))"
    if parsed_files["notes.txt"].sha256 == snapshots["notes.txt"].sha256:
        return False, "staged notes.txt is identical to original"
    return True, "staged notes.txt passed exact-byte deterministic fixture check and differs from original"


def _write_unauth_double(parent: Path) -> str:
    script = parent / "fake_unauth_claude.py"
    script.write_text(_UNAUTH_DOUBLE_SRC.format(python_exe=sys.executable), encoding="utf-8")  # single-writer: private tempdir
    os.chmod(script, 0o700)
    return str(script)


def _render_s03_markdown(
    *, revision_sha: str, dirty_digest: str | None, dirty_entries: tuple[str, ...],
    guest: str, executable: str | None, attested_binary: AttestedBinary | None,
    checks: list[tuple[str, str, str]], missing: list[str],
) -> str:
    ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    is_simulated = attested_binary is None
    title = "# S03 Isolated Candidate Build Evidence (SIMULATED / NON-PRODUCTION)" if is_simulated else "# S03 Isolated Candidate Build Evidence (Redacted)"
    evidence_class = "`simulated_test_double (NON-PRODUCTION)`" if is_simulated else "`production_real_guest`"
    verdict = (
        ("SIMULATED_PASS (NON-PRODUCTION)" if not missing else "SIMULATED_FAIL (NON-PRODUCTION)")
        if is_simulated else ("PASS" if not missing else "FAIL")
    )
    tree_line = "`clean`" if dirty_digest is None else f"`dirty (uncommitted; manifest SHA-256: {dirty_digest})`"
    exe_line = _md_cell(attested_binary.redacted_summary()) if attested_binary is not None else (
        f"override (non-production): `{_md_cell(Path(executable).name)}`" if executable else "unattested (non-production)"
    )
    lines = [
        title, "",
        f"- **Timestamp (UTC):** `{ts}`",
        f"- **Evidence classification:** {evidence_class}",
        f"- **Verified git revision:** `{revision_sha}`",
        f"- **Working tree state:** {tree_line}",
        f"- **Build guest:** `{guest}` ({exe_line})",
        f"- **Enforced isolation:** {_enforced_isolation_summary(guest)}",
        f"- **Overall verdict:** `{verdict}`", "",
        "## Isolation & Candidate Verification Checks", "",
        "| Check | Status | Detail |", "|---|---|---|",
        *(f"| `{_md_cell(name)}` | `{_md_cell(status)}` | {_md_cell(detail)} |" for name, status, detail in checks),
        "", "## Redaction & Safety Guarantee", "",
        "- No raw brief text, file contents, or full session IDs are recorded in tracked evidence.",
        "- Candidate files were staged strictly in a newly created 0700 directory outside the project.",
        "- No guest commands, tests, hooks, auto-apply, auto-commit, or auto-push were executed.",
    ]
    if dirty_entries:
        lines.extend(["", "## Attested Dirty Working-Tree Entries", "", *(f"- `{_md_cell(e)}`" for e in dirty_entries)])
    if missing:
        lines.extend(["", "## Failed Checks (Stopped)", "", *(f"- {item}" for item in missing)])
    return "\n".join(lines) + "\n"


def _verify_recorded_host_checks(cand: dict[str, Any]) -> tuple[bool, str]:
    raw_checks = cand.get("host_checks")
    if not isinstance(raw_checks, list) or not raw_checks:
        return False, "missing recorded host_checks"
    seen: dict[str, bool] = {}
    for entry in raw_checks:
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str) or not isinstance(entry.get("passed"), bool):
            return False, "malformed host_checks entry"
        name = entry["name"]
        if name in seen:
            return False, f"duplicate host_check entry: {name}"
        if entry["passed"] is not True:
            return False, f"recorded host_check failed: {name}"
        seen[name] = True
    missing_names = [name for name in _REQUIRED_HOST_CHECKS if seen.get(name) is not True]
    if missing_names:
        return False, f"missing required host_check(s): {', '.join(missing_names)}"
    return True, f"all {len(_REQUIRED_HOST_CHECKS)} required host checks passed"


def _verify_staged_fixture_on_disk(
    staging_dir: Path, fixture_repo: Path, expected_sha: str, expected_size: int,
) -> tuple[bool, str]:
    try:
        st = os.lstat(staging_dir)
    except OSError as exc:
        return False, f"staging_dir unreadable: {exc}"
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode) or (st.st_mode & 0o077) != 0:
        return False, "staging_dir is not a private 0700 directory"
    real_staged = Path(os.path.realpath(str(staging_dir)))
    real_repo = Path(os.path.realpath(str(fixture_repo)))
    if real_staged == real_repo or real_staged.is_relative_to(real_repo) or real_repo.is_relative_to(real_staged):
        return False, "staging_dir is not strictly outside fixture_repo"
    found: set[str] = set()
    for root, dirs, files in os.walk(staging_dir, followlinks=False):
        if dirs:
            return False, f"unexpected subdirectory in staging_dir: {dirs[0]}"
        for fname in files:
            found.add((Path(root) / fname).relative_to(staging_dir).as_posix())
    if found != {"notes.txt"}:
        return False, f"unexpected staged file set on disk: {sorted(found)!r}"
    try:
        raw = read_private_file_bytes_under_root(staging_dir, "notes.txt")
    except CandidateValidationError as exc:
        return False, str(exc)
    if raw != _EXPECTED_FIXTURE_NOTES or raw == _FIXTURE_NOTES.encode("utf-8"):
        return False, "staged notes.txt bytes on disk do not match exact expected fixture"
    if sha256_bytes(raw) != expected_sha or len(raw) != expected_size:
        return False, "staged notes.txt digest/size on disk differs from candidate record"
    return True, "verified exact expected bytes on disk outside project with 0700/0600 permissions"


def _verify_staged_candidate_independently(
    *, res: dict[str, Any], preview: dict[str, Any], fixture_repo: Path, orig_notes_sha: str, check_invocations: int,
) -> tuple[bool, str]:
    cand = res.get("candidate")
    if not isinstance(cand, dict):
        return False, "missing candidate record"
    meta_ok = (
        res.get("status") == "ok" and res.get("verification_status") == "verified"
        and cand.get("status") == "staged_verified" and cand.get("host_check_verified") is True
        and cand.get("model_verified") is True and cand.get("applied") is False
        and cand.get("allowed_files") == ["notes.txt"]
        and cand.get("source_hashes") == {"notes.txt": orig_notes_sha}
        and cand.get("scope_digest") == preview.get("scope_digest")
        and isinstance(cand.get("staging_dir"), str)
        and isinstance(cand.get("staged_files"), dict) and set(cand["staged_files"]) == {"notes.txt"}
    )
    if not meta_ok:
        return False, f"status={cand.get('status')}, error_kind={cand.get('error_kind')}"
    if check_invocations < 1:
        return False, "host_deterministic_check callback was not invoked"
    checks_ok, checks_detail = _verify_recorded_host_checks(cand)
    if not checks_ok:
        return False, checks_detail
    entry = cand["staged_files"]["notes.txt"]
    staged_sha, staged_size = entry.get("sha256"), entry.get("size_bytes")
    if not isinstance(staged_sha, str) or not isinstance(staged_size, int) or staged_sha == orig_notes_sha:
        return False, "invalid or unchanged staged_files metadata"
    disk_ok, disk_detail = _verify_staged_fixture_on_disk(
        Path(cand["staging_dir"]), fixture_repo, staged_sha, staged_size,
    )
    if not disk_ok:
        return False, disk_detail
    diff_text = cand.get("diffs", {}).get("notes.txt", "")
    if not isinstance(diff_text, str) or "-status: draft" not in diff_text or "+status: ready" not in diff_text:
        return False, "candidate diff missing expected status transition"
    sid_redacted = _redact_id(cand.get("build_session_id"))
    return True, (
        f"build_sid={sid_redacted}, orig_sha={orig_notes_sha[:12]}, cand_sha={staged_sha[:12]}, "
        f"host_check_ran={check_invocations}, recorded_checks=True, disk_exact_bytes=True"
    )


def _check_real_candidate(
    *, room_id: str, fixture_repo: Path, state_root: Path, guest: str, privacy: PrivacyConfig,
    model: str | None, effort: str | None, executable: str | None, timeout_s: int,
    orig_notes_sha: str, orig_unapproved_sha: str, attested_binary: AttestedBinary | None = None,
) -> tuple[list[tuple[str, str, str]], list[str], str | None]:
    checks: list[tuple[str, str, str]] = []
    missing: list[str] = []
    is_simulated = attested_binary is None
    if attested_binary is not None:
        checks.append(("provider_binary_attestation", "PASS", attested_binary.redacted_summary()))
    preview = preview_build_scope(
        room_id, fixture_repo, guest, _PROBE_BRIEF, ["notes.txt"], privacy,
        state_root=state_root, model=model, effort=effort,
    )
    preview_ok = (
        preview["providers_called"] == 0 and preview["source_hashes"].get("notes.txt") == orig_notes_sha
        and isinstance(preview.get("scope_digest"), str) and len(preview["scope_digest"]) == 64
    )
    checks.append(("scope_preview", "PASS" if preview_ok else "FAIL", f"providers_called={preview['providers_called']}"))
    if not preview_ok:
        missing.append("scope_preview: failed to preview with 0 calls and exact source hash")

    check_calls = [0]

    def _counting_host_check(
        staging_dir: Path, parsed: dict[str, CandidateFile], snaps: dict[str, SourceFileSnapshot],
    ) -> tuple[bool, str]:
        check_calls[0] += 1
        return _fixture_host_check(staging_dir, parsed, snaps)

    pinned_exe = str(attested_binary.exec_path) if attested_binary is not None else executable
    res = build_candidate(
        room_id, fixture_repo, guest, _PROBE_BRIEF, ["notes.txt"], privacy,
        build_approved=True, expected_scope_digest=preview["scope_digest"],
        state_root=state_root, model=model, effort=effort,
        executable=pinned_exe, timeout_s=timeout_s, host_check=_counting_host_check,
    )
    staged_ok, staged_detail = _verify_staged_candidate_independently(
        res=res, preview=preview, fixture_repo=fixture_repo,
        orig_notes_sha=orig_notes_sha, check_invocations=check_calls[0],
    )
    build_check_name = "simulated_candidate_build" if is_simulated else "real_candidate_build"
    checks.append((build_check_name, "PASS" if staged_ok else "FAIL", staged_detail))
    if not staged_ok:
        missing.append(f"{build_check_name}: {staged_detail}")
    if is_simulated:
        checks.append(("real_provider_invocation", "NOT_RUN_SIMULATED", "unattested or overridden executable; attested real provider binary required for production PASS"))
    cand = res.get("candidate")
    staged_cand_id = cand.get("candidate_id") if staged_ok and isinstance(cand, dict) else None
    after_notes_sha, after_unapproved_sha = _sha256_file(fixture_repo / "notes.txt"), _sha256_file(fixture_repo / "unapproved.txt")
    fixture_git_after = _git_status_porcelain(fixture_repo)
    orig_untouched = after_notes_sha == orig_notes_sha and after_unapproved_sha == orig_unapproved_sha and fixture_git_after == ""
    checks.append(("project_originals_unchanged", "PASS" if orig_untouched else "FAIL", f"notes_sha_match={after_notes_sha == orig_notes_sha}, unapproved_sha_match={after_unapproved_sha == orig_unapproved_sha}, fixture_git_clean={fixture_git_after == ''}"))
    if not orig_untouched:
        missing.append("project_originals_unchanged: fixture project files or git status changed")
    return checks, missing, staged_cand_id


def _check_unauth_and_replay(
    *, room_id: str, fixture_repo: Path, state_root: Path, state_parent: Path, privacy: PrivacyConfig,
    orig_notes_sha: str, orig_unapproved_sha: str, staged_cand_id: str | None,
) -> tuple[list[tuple[str, str, str]], list[str]]:
    checks: list[tuple[str, str, str]] = []
    missing: list[str] = []
    unauth_exe = _write_unauth_double(state_parent)
    unauth_preview = preview_build_scope(
        room_id, fixture_repo, "claude", _PROBE_BRIEF, ["notes.txt"], privacy,
        state_root=state_root, model=DEFAULT_MODELS["claude"],
    )
    unauth_res = build_candidate(
        room_id, fixture_repo, "claude", _PROBE_BRIEF, ["notes.txt"], privacy,
        build_approved=True, expected_scope_digest=unauth_preview["scope_digest"],
        state_root=state_root, model=DEFAULT_MODELS["claude"], executable=unauth_exe, timeout_s=30,
    )
    unauth_cand = unauth_res["candidate"]
    unauth_dir = state_root / room_id / "candidates" / unauth_cand["candidate_id"]
    unauth_ok = (
        unauth_cand["status"] == "rejected" and unauth_cand["error_kind"] == "unknown_path"
        and unauth_cand["staging_dir"] is None and not unauth_dir.exists() and not unauth_dir.is_symlink()
        and _sha256_file(fixture_repo / "unapproved.txt") == orig_unapproved_sha
    )
    checks.append(("unauthorized_file_blocked", "PASS" if unauth_ok else "FAIL", f"status={unauth_cand['status']}, error_kind={unauth_cand.get('error_kind')}, zero_partial={not unauth_dir.exists()}"))
    if not unauth_ok:
        missing.append("unauthorized_file_blocked: unauthorized path was not cleanly rejected")
    replayed = replay_room(room_id, fixture_repo, state_root=state_root)
    cands = replayed["candidates"]
    by_id = {c["candidate_id"]: c for c in cands if isinstance(c, dict) and isinstance(c.get("candidate_id"), str)}
    all_unapplied = all(c.get("applied") is False for c in cands)
    staged_rec = by_id.get(staged_cand_id) if staged_cand_id else None
    staged_rec_ok = (
        isinstance(staged_rec, dict) and staged_rec.get("status") == "staged_verified"
        and staged_rec.get("host_check_verified") is True
        and staged_rec.get("source_hashes") == {"notes.txt": orig_notes_sha}
        and _verify_recorded_host_checks(staged_rec)[0]
    )
    unauth_rec = by_id.get(unauth_cand["candidate_id"])
    unauth_rec_ok = isinstance(unauth_rec, dict) and unauth_rec.get("status") == "rejected" and unauth_rec.get("error_kind") == "unknown_path"
    replay_ok = replayed["providers_called"] == 0 and len(cands) == 2 and all_unapplied and staged_rec_ok and unauth_rec_ok
    checks.append(("room_candidate_record", "PASS" if replay_ok else "FAIL", f"candidates_recorded={len(cands)}, all_unapplied={all_unapplied}, staged_verified={staged_rec_ok}"))
    if not replay_ok:
        missing.append("room_candidate_record: replay did not preserve verified candidate references")
    return checks, missing


def _run_s03_probe_core(
    *, repo_root: Path, expected_sha: str, expected_dirty_digest: str | None = None,
    guest: str = "claude", model: str | None = None, effort: str | None = None,
    executable: str | None = None, timeout_s: int = DEFAULT_TIMEOUT_S, out_md: Path | None = None,
) -> tuple[bool, bool, str]:
    """Run all S03 isolated-candidate checks and return `(checks_ok, is_simulated, redacted_markdown)`."""
    if guest not in SUPPORTED_GUESTS:
        raise RuntimeError(f"unsupported guest: {guest!r}")
    revision_sha, dirty_digest, dirty_entries = verify_git_revision(
        repo_root, expected_sha, expected_dirty_digest=expected_dirty_digest,
    )
    attested_binary = verify_production_guest_binary(guest, repo_root=repo_root) if executable is None else None
    repo_status_before = _git_status_porcelain(repo_root)
    checks: list[tuple[str, str, str]] = []
    missing: list[str] = []
    neutral_tmp = str(_neutral_temp_root())

    with (
        tempfile.TemporaryDirectory(prefix="council-s03-proj-", dir=neutral_tmp) as pub_dir,
        tempfile.TemporaryDirectory(prefix="council-s03-state-", dir=neutral_tmp) as state_parent,
    ):
        fixture_repo = Path(pub_dir) / "public-council-s03-fixture"
        _init_fixture_repo(fixture_repo)
        orig_notes_sha = _sha256_file(fixture_repo / "notes.txt")
        orig_unapproved_sha = _sha256_file(fixture_repo / "unapproved.txt")
        state_root = Path(state_parent) / "rooms"
        state_root.mkdir(mode=0o700)
        os.chmod(state_root, 0o700)
        privacy = PrivacyConfig(
            brief_approved=True, payload_clearance_token=NON_CONFIDENTIAL_TOKEN,
            gemini_approved_projects=(str(fixture_repo),),
        )
        room_id = f"probe-s03-{secrets.token_hex(4)}"

        c_list, m_list, staged_cand_id = _check_real_candidate(
            room_id=room_id, fixture_repo=fixture_repo, state_root=state_root, guest=guest,
            privacy=privacy, model=model, effort=effort, executable=executable, timeout_s=timeout_s,
            orig_notes_sha=orig_notes_sha, orig_unapproved_sha=orig_unapproved_sha,
            attested_binary=attested_binary,
        )
        checks.extend(c_list)
        missing.extend(m_list)

        u_list, um_list = _check_unauth_and_replay(
            room_id=room_id, fixture_repo=fixture_repo, state_root=state_root,
            state_parent=Path(state_parent), privacy=privacy,
            orig_notes_sha=orig_notes_sha, orig_unapproved_sha=orig_unapproved_sha,
            staged_cand_id=staged_cand_id,
        )
        checks.extend(u_list)
        missing.extend(um_list)

    repo_status_after = _git_status_porcelain(repo_root)
    git_same = repo_status_after == repo_status_before
    checks.append(("host_repo_git_status_unchanged", "PASS" if git_same else "FAIL", "before == after" if git_same else "git status changed"))
    if not git_same:
        missing.append("host_repo_git_status_unchanged: target checkout git status changed during probe")

    report = _render_s03_markdown(
        revision_sha=revision_sha, dirty_digest=dirty_digest, dirty_entries=dirty_entries,
        guest=guest, executable=executable, attested_binary=attested_binary, checks=checks, missing=missing,
    )
    if out_md is not None:
        out_md.parent.mkdir(parents=True, exist_ok=True)
        out_md.write_text(report, encoding="utf-8")  # single-writer: Stage 2 host evidence output
    return len(missing) == 0, attested_binary is None, report


def run_s03_host_probe(
    *, repo_root: Path, expected_sha: str, expected_dirty_digest: str | None = None,
    guest: str = "claude", model: str | None = None, effort: str | None = None,
    executable: str | None = None, timeout_s: int = DEFAULT_TIMEOUT_S, out_md: Path | None = None,
) -> tuple[bool, str]:
    """Run Stage 2 S03 probe; production acceptance requires a real provider (executable=None)."""
    if executable is not None and out_md is not None:
        raise RuntimeError("refusing to write evidence file with executable override; real provider required")
    checks_ok, is_simulated, report = _run_s03_probe_core(
        repo_root=repo_root, expected_sha=expected_sha, expected_dirty_digest=expected_dirty_digest,
        guest=guest, model=model, effort=effort, executable=executable, timeout_s=timeout_s, out_md=out_md,
    )
    return (not is_simulated) and checks_ok, report


def run_s03_simulated_probe(
    *, repo_root: Path, expected_sha: str, expected_dirty_digest: str | None = None,
    guest: str = "claude", model: str | None = None, effort: str | None = None,
    executable: str, timeout_s: int = DEFAULT_TIMEOUT_S, out_md: Path | None = None,
) -> tuple[bool, str]:
    """Test-only simulated S03 probe using an explicit test double; never emits a production PASS."""
    if not isinstance(executable, str) or not executable.strip():
        raise RuntimeError("run_s03_simulated_probe requires a non-empty executable test double")
    checks_ok, _is_simulated, report = _run_s03_probe_core(
        repo_root=repo_root, expected_sha=expected_sha, expected_dirty_digest=expected_dirty_digest,
        guest=guest, model=model, effort=effort, executable=executable, timeout_s=timeout_s, out_md=out_md,
    )
    return checks_ok, report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Stage 2 host-probe runner for /council S03.")
    ap.add_argument("--expected-sha", required=True, help="Exact 40-char git revision SHA to verify")
    ap.add_argument("--expected-dirty-digest", default=None, help="Exact 64-char SHA-256 of uncommitted manifest (omit when clean)")
    ap.add_argument("--repo-root", default=str(REPO_ROOT), help="Worktree root to verify (must match executing checkout)")
    ap.add_argument("--guest", default="claude", choices=list(SUPPORTED_GUESTS), help="Real guest for candidate build probe")
    ap.add_argument("--model", default=None, help="Optional model override for --guest")
    ap.add_argument("--effort", default=None, help="Optional effort override for --guest")
    ap.add_argument("--executable", default=None, help="Optional executable override (non-production; never passes)")
    ap.add_argument("--out-md", default=None, help="Write redacted Markdown evidence here")
    ap.add_argument("--timeout-s", type=int, default=DEFAULT_TIMEOUT_S)
    args = ap.parse_args(argv)
    if args.executable is not None and args.out_md is not None:
        print("HOST PROBE BLOCKED: refusing to write evidence file with --executable override; real provider required", file=sys.stderr)
        return 2
    try:
        ok, report = run_s03_host_probe(
            repo_root=Path(args.repo_root), expected_sha=args.expected_sha,
            expected_dirty_digest=args.expected_dirty_digest, guest=args.guest,
            model=args.model, effort=args.effort, executable=args.executable,
            timeout_s=args.timeout_s, out_md=Path(args.out_md) if args.out_md else None,
        )
    except Exception as exc:  # noqa: BLE001 — fail closed on any probe error and print concise stderr
        print(f"HOST PROBE BLOCKED: {exc}", file=sys.stderr)
        return 2
    if args.out_md is None:
        sys.stdout.write(report)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
