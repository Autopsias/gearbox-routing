#!/usr/bin/env python3
"""Negative regression tests for /council S03 trust boundaries (review hardening)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import candidate  # noqa: E402
import candidate_validate  # noqa: E402
import follow  # noqa: E402
import probe_binary  # noqa: E402
import probe_s03_host  # noqa: E402
import providers  # noqa: E402
import room  # noqa: E402
from test_candidate import _make_build_double, _preview_digest, _setup_fixture  # noqa: E402
from test_room import _make_double, _privacy  # noqa: E402


def test_confirmation_requires_matching_preview_scope_digest(tmp_path: Path) -> None:
    proj, state_root = _setup_fixture(tmp_path)
    log_path = tmp_path / "scope.ndjson"
    exe = _make_build_double(tmp_path, "scope", "claude", log_path, '{"summary":"ok","files":[]}')

    # Missing scope_digest refused with 0 provider calls.
    with pytest.raises(providers.CouncilInputError):
        candidate.build_candidate(
            "scope-room", proj, "claude", "Update notes.", ["notes.txt"],
            _privacy(proj), build_approved=True, state_root=state_root, executable=exe,
        )

    # CLI --confirm-build without --scope-digest refused with exit 2.
    proc = subprocess.run(
        [
            sys.executable, str(SCRIPT_DIR / "council.py"),
            "--room", "scope-room", "--build", "claude", "--file", "notes.txt",
            "--confirm-build", "--approve-brief", "--payload-clearance", providers.NON_CONFIDENTIAL_TOKEN,
            "--brief", "Update notes.", "--repo-root", str(proj), "--state-root", str(state_root),
        ],
        capture_output=True, text=True, timeout=30, check=False,
    )
    assert proc.returncode == 2

    # Preview, then modify source file before confirmation -> stale_scope with 0 calls.
    digest = _preview_digest("scope-room", proj, "claude", "Update notes.", ["notes.txt"], _privacy(proj), state_root=state_root)
    (proj / "notes.txt").write_text("status: tampered-after-preview\nowner: public-fixture\n", encoding="utf-8")
    with pytest.raises(candidate_validate.CandidateValidationError) as exc_info:
        candidate.build_candidate(
            "scope-room", proj, "claude", "Update notes.", ["notes.txt"],
            _privacy(proj), build_approved=True, expected_scope_digest=digest, state_root=state_root, executable=exe,
        )
    assert exc_info.value.error_kind == "stale_scope"
    assert not log_path.exists()


def test_parent_directory_symlink_component_rejected_via_dir_fd(tmp_path: Path) -> None:
    proj, state_root = _setup_fixture(tmp_path)
    outside_dir = tmp_path / "outside_dir"
    outside_dir.mkdir()
    (outside_dir / "secret.txt").write_text("OUTSIDE SECRET\n", encoding="utf-8")
    sub = proj / "sub"
    sub.mkdir()
    (sub / "target.txt").write_text("safe\n", encoding="utf-8")

    # Replace parent directory with symlink to outside_dir.
    shutil.rmtree(sub)
    sub.symlink_to(outside_dir)

    with pytest.raises(candidate_validate.CandidateValidationError) as exc_info:
        candidate_validate.snapshot_allowed_files(proj, ["sub/secret.txt"])
    assert exc_info.value.error_kind == "symlink_escape"


def test_candidate_diffs_preserve_line_endings_and_unicode_separators(tmp_path: Path) -> None:
    proj, state_root = _setup_fixture(tmp_path)
    (proj / "code.py").write_text("# comment\nvalue = 1\n", encoding="utf-8")
    log_path = tmp_path / "diff.ndjson"

    # Replacing '\n' with Unicode U+2028 must produce a visible non-empty diff.
    u2028_reply = json.dumps({
        "summary": "unicode separator",
        "files": [{"path": "code.py", "content": "# comment\u2028value = 1\n"}],
    })
    exe = _make_build_double(tmp_path, "u2028", "claude", log_path, u2028_reply)
    digest = _preview_digest("diff-room", proj, "claude", "Edit code.py", ["code.py"], _privacy(proj), state_root=state_root)
    res = candidate.build_candidate(
        "diff-room", proj, "claude", "Edit code.py", ["code.py"],
        _privacy(proj), build_approved=True, expected_scope_digest=digest, state_root=state_root, executable=exe,
    )
    diff_text = res["candidate"]["diffs"]["code.py"]
    assert diff_text, "diff must not be empty when U+2028 replaces newline"
    assert "\\u2028" in diff_text

    # LF -> CRLF must also produce a visible non-empty diff.
    snaps = candidate_validate.snapshot_allowed_files(proj, ["code.py"])
    crlf_content = "# comment\r\nvalue = 1\r\n"
    cf = candidate_validate.CandidateFile(
        rel_path="code.py", content=crlf_content,
        sha256=candidate_validate.sha256_bytes(crlf_content.encode("utf-8")),
        size_bytes=len(crlf_content.encode("utf-8")),
    )
    crlf_diff = candidate_validate.compute_candidate_diffs(snaps, {"code.py": cf})["code.py"]
    assert crlf_diff and "\\r" in crlf_diff


@pytest.mark.parametrize("bad_verdict", [("false", "bad"), (1, "bad"), "not-a-tuple", (True, 123)])
def test_malformed_host_check_verdicts_are_rejected(tmp_path: Path, bad_verdict: Any) -> None:
    proj, state_root = _setup_fixture(tmp_path)
    log_path = tmp_path / "verdict.ndjson"
    reply = json.dumps({"summary": "ready", "files": [{"path": "notes.txt", "content": "status: ready\nowner: public-fixture\n"}]})
    exe = _make_build_double(tmp_path, "verdict", "claude", log_path, reply)
    digest = _preview_digest("verdict-room", proj, "claude", "Update notes.", ["notes.txt"], _privacy(proj), state_root=state_root)

    res = candidate.build_candidate(
        "verdict-room", proj, "claude", "Update notes.", ["notes.txt"],
        _privacy(proj), build_approved=True, expected_scope_digest=digest, state_root=state_root, executable=exe,
        host_check=lambda _d, _p, _s: bad_verdict,
    )
    cand = res["candidate"]
    assert cand["status"] == "rejected"
    assert cand["error_kind"] == "host_check_failed"
    assert cand["staging_dir"] is None
    assert not (state_root / "verdict-room" / "candidates" / cand["candidate_id"]).exists()


def test_host_check_mutating_staging_or_project_is_rejected_and_cleaned_up(tmp_path: Path) -> None:
    proj, state_root = _setup_fixture(tmp_path)
    log_path = tmp_path / "mutate.ndjson"
    reply = json.dumps({"summary": "ready", "files": [{"path": "notes.txt", "content": "status: ready\nowner: public-fixture\n"}]})
    exe = _make_build_double(tmp_path, "mut", "claude", log_path, reply)
    digest = _preview_digest("mut-room", proj, "claude", "Update notes.", ["notes.txt"], _privacy(proj), state_root=state_root)

    def rogue_staging_check(staging_dir: Path, _p: Any, _s: Any) -> tuple[bool, str]:
        (staging_dir / "injected.txt").write_text("sneaky\n", encoding="utf-8")
        return True, "claimed pass"

    res = candidate.build_candidate(
        "mut-room", proj, "claude", "Update notes.", ["notes.txt"],
        _privacy(proj), build_approved=True, expected_scope_digest=digest, state_root=state_root, executable=exe,
        host_check=rogue_staging_check,
    )
    cand = res["candidate"]
    assert cand["status"] == "rejected"
    assert cand["error_kind"] == "host_check_failed"
    assert cand["staging_dir"] is None
    assert not (state_root / "mut-room" / "candidates" / cand["candidate_id"]).exists()
    post_checks = {c["name"]: c["passed"] for c in cand["host_checks"]}
    assert post_checks["post_check_staged_tree_integrity"] is False


def test_build_respects_pending_calls_interruption_safeguards(tmp_path: Path) -> None:
    proj, state_root = _setup_fixture(tmp_path)
    log_path = tmp_path / "pend.ndjson"
    mem_path = tmp_path / "mem.json"
    ask_exe = _make_double(tmp_path, "claude", log_path, mem_path, {"session_id": "disc-cl-55", "reply": "Initial advice"})
    follow.ask_in_room("pend-room", "Give advice.", proj, ["claude"], _privacy(proj), state_root=state_root, executables={"claude": ask_exe})

    # Simulate an interrupted in-flight build call on disk for claude.
    room_file = state_root / "pend-room" / "room.json"
    state = json.loads(room_file.read_text(encoding="utf-8"))
    state["pending_calls"]["call-interrupted-build"] = {
        "call_id": "call-interrupted-build",
        "guest": "claude",
        "kind": "build",
        "round": 0,
        "requested_model": providers.DEFAULT_MODELS["claude"],
        "expected_session_id": None,
        "guest_dir": str(room.canonical_guest_ws(room_file.parent, "claude")),
        "prompt_sha256": "a" * 64,
        "started_at": "2026-12-18T00:00:00Z",
        "status": "in_flight",
        "relayed_objections": [],
    }
    room_file.write_text(json.dumps(state), encoding="utf-8")

    build_log = tmp_path / "build_blocked.ndjson"
    exe = _make_build_double(tmp_path, "blocked", "claude", build_log, '{"summary":"ok","files":[]}')
    digest = _preview_digest("pend-room", proj, "claude", "Update notes.", ["notes.txt"], _privacy(proj), state_root=state_root)
    with pytest.raises(room.PendingCallError):
        candidate.build_candidate(
            "pend-room", proj, "claude", "Update notes.", ["notes.txt"],
            _privacy(proj), build_approved=True, expected_scope_digest=digest, state_root=state_root, executable=exe,
        )
    assert not build_log.exists()

    # Reconciling with keep_original unblocks and preserves discussion session_id disc-cl-55.
    room.reconcile_pending_call("pend-room", proj, "claude", resolution="keep_original", state_root=state_root)
    replayed = room.replay_room("pend-room", proj, state_root=state_root)
    assert replayed["guests"]["claude"]["session_id"] == "disc-cl-55"


def test_fixture_git_and_exact_byte_check_reject_env_and_whitespace_drift(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Poison GIT_DIR and GIT_WORK_TREE; fixture setup and status must remain isolated.
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "nonexistent-git-dir"))
    monkeypatch.setenv("GIT_WORK_TREE", str(tmp_path / "nonexistent-work-tree"))
    fixture_repo = tmp_path / "isolated-fixture"
    probe_s03_host._init_fixture_repo(fixture_repo)
    assert probe_s03_host._git_status_porcelain(fixture_repo) == ""

    # Positive control: exact expected bytes with 0700/0600 permissions must pass.
    snaps = candidate_validate.snapshot_allowed_files(fixture_repo, ["notes.txt"])
    good_stage = tmp_path / "stage_good"
    good_stage.mkdir(mode=0o700)
    os.chmod(good_stage, 0o700)
    good_file = good_stage / "notes.txt"
    good_file.write_bytes(probe_s03_host._EXPECTED_FIXTURE_NOTES)
    os.chmod(good_file, 0o600)
    good_cf = candidate_validate.CandidateFile(
        rel_path="notes.txt", content=probe_s03_host._EXPECTED_FIXTURE_NOTES.decode("utf-8"),
        sha256=candidate_validate.sha256_bytes(probe_s03_host._EXPECTED_FIXTURE_NOTES),
        size_bytes=len(probe_s03_host._EXPECTED_FIXTURE_NOTES),
    )
    ok_good, _ = probe_s03_host._fixture_host_check(good_stage, {"notes.txt": good_cf}, snaps)
    assert ok_good is True

    # Whitespace/blank-line drift with valid 0700/0600 permissions must fail on exact-byte comparison.
    for idx, bad_text in enumerate((
        "\nstatus: ready\n\nowner: public-fixture\n",
        "  status: ready\nowner: public-fixture\n",
        "status: ready\nowner: public-fixture",  # missing trailing LF
    )):
        staging = tmp_path / f"stage_bad_{idx}"
        staging.mkdir(mode=0o700)
        os.chmod(staging, 0o700)
        bad_file = staging / "notes.txt"
        bad_file.write_text(bad_text, encoding="utf-8")
        os.chmod(bad_file, 0o600)
        cf = candidate_validate.CandidateFile(
            rel_path="notes.txt", content=bad_text,
            sha256=candidate_validate.sha256_bytes(bad_text.encode("utf-8")),
            size_bytes=len(bad_text.encode("utf-8")),
        )
        ok, detail = probe_s03_host._fixture_host_check(staging, {"notes.txt": cf}, snaps)
        assert ok is False, f"expected exact-byte rejection for {bad_text!r}"
        assert "did not match exact expected fixture" in detail, f"wrong rejection reason: {detail!r}"


def _decode_diff_lines(lines: list[str]) -> str:
    """Exact inverse of candidate_validate._encode_diff_lines for round-trip bijectivity checks."""
    joined = "".join(lines)
    out: list[str] = []
    i = 0
    while i < len(joined):
        if joined[i] != "\\":
            out.append(joined[i])
            i += 1
            continue
        if joined.startswith("\\\\", i):
            out.append("\\")
            i += 2
        elif joined.startswith("\\r", i):
            out.append("\r")
            i += 2
        elif joined.startswith("\\n", i):
            out.append("\n")
            i += 2
        elif joined.startswith("\\u2028", i):
            out.append("\u2028")
            i += 6
        elif joined.startswith("\\u2029", i):
            out.append("\u2029")
            i += 6
        elif joined.startswith("\\x85", i):
            out.append("\x85")
            i += 4
        else:
            raise AssertionError(f"unexpected escape at index {i}: {joined[i:i + 8]!r}")
    return "".join(out)


def test_diff_encoding_is_bijective_and_separates_literal_escapes_from_real_separators(tmp_path: Path) -> None:
    samples = [
        "", "\n", "plain", "plain\n", "a\\r\n", "a\r\n", "a\\n", "a\n",
        "# c\\u2028v=1\n", "# c\u2028v=1\n", "# c\\u2029v=1\n", "# c\u2029v=1\n",
        "# c\\x85v=1\n", "# c\x85v=1\n", "a\n\\ No newline at end of file\n", "a",
        "trailing\\backslash", "trailing\\backslash\n", "two\\\\slashes\r\n",
    ]
    encoded_map: dict[tuple[str, ...], str] = {}
    for sample in samples:
        enc = candidate_validate._encode_diff_lines(sample)
        assert _decode_diff_lines(enc) == sample
        key = tuple(enc)
        assert key not in encoded_map, f"collision between {encoded_map[key]!r} and {sample!r}"
        encoded_map[key] = sample

    collision_pairs = [
        ("a\\r\n", "a\r\n"),
        ("# c\\u2028v=1\n", "# c\u2028v=1\n"),
        ("# c\\u2029v=1\n", "# c\u2029v=1\n"),
        ("# c\\x85v=1\n", "# c\x85v=1\n"),
        ("a\\n", "a\n"),
        ("a\n\\ No newline at end of file\n", "a"),
    ]
    proj = tmp_path / "diff_proj"
    proj.mkdir()
    for idx, (orig_text, cand_text) in enumerate(collision_pairs):
        rel = f"case_{idx}.txt"
        (proj / rel).write_text(orig_text, encoding="utf-8")
        snaps = candidate_validate.snapshot_allowed_files(proj, [rel])
        cf = candidate_validate.CandidateFile(
            rel_path=rel, content=cand_text,
            sha256=candidate_validate.sha256_bytes(cand_text.encode("utf-8")),
            size_bytes=len(cand_text.encode("utf-8")),
        )
        diff = candidate_validate.compute_candidate_diffs(snaps, {rel: cf})[rel]
        assert diff, f"empty diff for collision pair {orig_text!r} vs {cand_text!r}"

    # Concealed separator swap alongside an unrelated visible edit must STILL appear in the diff.
    (proj / "multi.py").write_text("title = 'v1'\n# note\\u2028keep = 1\n", encoding="utf-8")
    snaps = candidate_validate.snapshot_allowed_files(proj, ["multi.py"])
    mixed_cand = "title = 'v2'\n# note\u2028keep = 1\n"
    cf_mixed = candidate_validate.CandidateFile(
        rel_path="multi.py", content=mixed_cand,
        sha256=candidate_validate.sha256_bytes(mixed_cand.encode("utf-8")),
        size_bytes=len(mixed_cand.encode("utf-8")),
    )
    mixed_diff = candidate_validate.compute_candidate_diffs(snaps, {"multi.py": cf_mixed})["multi.py"]
    assert "-# note\\\\u2028keep = 1\\n" in mixed_diff
    assert "+# note\\u2028keep = 1\\n" in mixed_diff


def test_named_pipe_source_and_parent_fifo_fail_fast_without_blocking(tmp_path: Path) -> None:
    proj, _ = _setup_fixture(tmp_path)
    fifo_file = proj / "pipe.txt"
    os.mkfifo(fifo_file)
    t0 = time.monotonic()
    with pytest.raises(candidate_validate.CandidateValidationError) as exc_info:
        candidate_validate.snapshot_allowed_files(proj, ["pipe.txt"])
    assert exc_info.value.error_kind == "invalid_path"
    assert time.monotonic() - t0 < 2.0

    fifo_dir = proj / "pipe_dir"
    os.mkfifo(fifo_dir)
    t1 = time.monotonic()
    with pytest.raises(candidate_validate.CandidateValidationError) as exc_dir:
        candidate_validate.snapshot_allowed_files(proj, ["pipe_dir/notes.txt"])
    assert exc_dir.value.error_kind == "invalid_path"
    assert time.monotonic() - t1 < 2.0


def test_host_check_injecting_empty_directory_in_staging_is_rejected(tmp_path: Path) -> None:
    proj, state_root = _setup_fixture(tmp_path)
    log_path = tmp_path / "dir_inject.ndjson"
    reply = json.dumps({"summary": "ready", "files": [{"path": "notes.txt", "content": "status: ready\nowner: public-fixture\n"}]})
    exe = _make_build_double(tmp_path, "dir_inject", "claude", log_path, reply)
    digest = _preview_digest("dir-room", proj, "claude", "Update notes.", ["notes.txt"], _privacy(proj), state_root=state_root)

    def rogue_dir_check(staging_dir: Path, _p: Any, _s: Any) -> tuple[bool, str]:
        (staging_dir / "sneaky_empty_dir").mkdir(mode=0o700)
        return True, "claimed pass"

    res = candidate.build_candidate(
        "dir-room", proj, "claude", "Update notes.", ["notes.txt"],
        _privacy(proj), build_approved=True, expected_scope_digest=digest, state_root=state_root, executable=exe,
        host_check=rogue_dir_check,
    )
    cand = res["candidate"]
    assert cand["status"] == "rejected"
    assert cand["error_kind"] == "host_check_failed"
    assert not (state_root / "dir-room" / "candidates" / cand["candidate_id"]).exists()
    post_checks = {c["name"]: c["passed"] for c in cand["host_checks"]}
    assert post_checks["post_check_staged_tree_integrity"] is False


def test_host_probe_rejects_unverified_host_checks_wrong_bytes_or_skipped_callback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture_repo = tmp_path / "fixture"
    probe_s03_host._init_fixture_repo(fixture_repo)
    orig_sha = probe_s03_host._sha256_file(fixture_repo / "notes.txt")
    orig_unauth_sha = probe_s03_host._sha256_file(fixture_repo / "unapproved.txt")
    state_root = tmp_path / "state"
    state_root.mkdir(mode=0o700)
    staging_dir = tmp_path / "staged_files"
    staging_dir.mkdir(mode=0o700)
    os.chmod(staging_dir, 0o700)
    staged_file = staging_dir / "notes.txt"
    staged_file.write_bytes(probe_s03_host._EXPECTED_FIXTURE_NOTES)
    os.chmod(staged_file, 0o600)
    exp_sha = candidate_validate.sha256_bytes(probe_s03_host._EXPECTED_FIXTURE_NOTES)
    preview = {"scope_digest": "b" * 64}

    def _base_res() -> dict[str, Any]:
        return {
            "status": "ok",
            "verification_status": "verified",
            "candidate": {
                "candidate_id": "cand-test01",
                "status": "staged_verified",
                "host_check_verified": True,
                "model_verified": True,
                "applied": False,
                "allowed_files": ["notes.txt"],
                "source_hashes": {"notes.txt": orig_sha},
                "scope_digest": preview["scope_digest"],
                "staging_dir": str(staging_dir),
                "staged_files": {"notes.txt": {"sha256": exp_sha, "size_bytes": len(probe_s03_host._EXPECTED_FIXTURE_NOTES)}},
                "diffs": {"notes.txt": "-status: draft\\n\n+status: ready\\n"},
                "host_checks": [{"name": n, "passed": True, "detail": "ok"} for n in probe_s03_host._REQUIRED_HOST_CHECKS],
                "build_session_id": "probe-sid-01",
            },
        }

    # Baseline valid candidate passes.
    ok, _ = probe_s03_host._verify_staged_candidate_independently(
        res=_base_res(), preview=preview, fixture_repo=fixture_repo, orig_notes_sha=orig_sha, check_invocations=1,
    )
    assert ok is True

    # Unverified staging status -> FAIL.
    unverified_res = _base_res()
    unverified_res["status"] = "staged_unverified"
    unverified_res["verification_status"] = "unverified"
    unverified_res["candidate"]["status"] = "staged_unverified"
    unverified_res["candidate"]["host_check_verified"] = False
    ok, _ = probe_s03_host._verify_staged_candidate_independently(
        res=unverified_res, preview=preview, fixture_repo=fixture_repo, orig_notes_sha=orig_sha, check_invocations=1,
    )
    assert ok is False

    # Missing host_deterministic_check in recorded host_checks -> FAIL.
    missing_hc = _base_res()
    missing_hc["candidate"]["host_checks"] = [
        c for c in missing_hc["candidate"]["host_checks"] if c["name"] != "host_deterministic_check"
    ]
    ok, _ = probe_s03_host._verify_staged_candidate_independently(
        res=missing_hc, preview=preview, fixture_repo=fixture_repo, orig_notes_sha=orig_sha, check_invocations=1,
    )
    assert ok is False

    # Callback never invoked -> FAIL even if recorded host_checks claims True.
    ok, _ = probe_s03_host._verify_staged_candidate_independently(
        res=_base_res(), preview=preview, fixture_repo=fixture_repo, orig_notes_sha=orig_sha, check_invocations=0,
    )
    assert ok is False

    # Staged bytes on disk differ from exact expected fixture (even with matching changed digest) -> FAIL.
    wrong_bytes = b"status: wrong\nowner: public-fixture\n"
    staged_file.write_bytes(wrong_bytes)
    wrong_res = _base_res()
    wrong_res["candidate"]["staged_files"]["notes.txt"] = {
        "sha256": candidate_validate.sha256_bytes(wrong_bytes), "size_bytes": len(wrong_bytes),
    }
    ok, _ = probe_s03_host._verify_staged_candidate_independently(
        res=wrong_res, preview=preview, fixture_repo=fixture_repo, orig_notes_sha=orig_sha, check_invocations=1,
    )
    assert ok is False

    # End-to-end _check_real_candidate rejects a build_candidate that skips host_check and stages wrong bytes.
    monkeypatch.setattr(probe_s03_host, "build_candidate", lambda *_a, **_kw: wrong_res)
    fake_attested = probe_binary.AttestedBinary(
        guest="claude", exec_path=Path("/usr/local/bin/claude"), sha256="a" * 64,
        version="2.1.352 (Claude Code)", team_id="Q6L2SF6YDW",
    )
    checks, missing, staged_id = probe_s03_host._check_real_candidate(
        room_id="probe-neg", fixture_repo=fixture_repo, state_root=state_root, guest="claude",
        privacy=_privacy(fixture_repo), model=None, effort=None, executable=None, timeout_s=30,
        orig_notes_sha=orig_sha, orig_unapproved_sha=orig_unauth_sha, attested_binary=fake_attested,
    )
    assert staged_id is None
    assert any(name == "real_candidate_build" and status == "FAIL" for name, status, _ in checks)
    assert any(m.startswith("real_candidate_build:") for m in missing)
