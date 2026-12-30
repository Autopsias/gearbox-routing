#!/usr/bin/env python3
"""Deterministic tests for /council S03 isolated candidate build, validation, and staging."""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import candidate  # noqa: E402
import candidate_validate  # noqa: E402
import follow  # noqa: E402
import probe_s03_host  # noqa: E402
import probe_traps  # noqa: E402
import providers  # noqa: E402
import room  # noqa: E402
from test_room import _make_double, _privacy, _read_log  # noqa: E402

_BUILD_DOUBLE_SRC = """#!{python_exe}
import json, os, sys
from pathlib import Path

cfg = json.loads({cfg_json!r})
stdin_text = sys.stdin.read()
with Path(cfg["log_path"]).open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({{"guest": cfg["guest"], "cwd": os.getcwd(), "argv": sys.argv[1:], "stdin": stdin_text}}) + "\\n")

if cfg.get("mutate_path"):
    Path(cfg["mutate_path"]).write_text(cfg["mutate_content"], encoding="utf-8")
if cfg.get("symlink_swap"):
    target = Path(cfg["symlink_swap"]["target"])
    link_to = Path(cfg["symlink_swap"]["link_to"])
    target.unlink()
    target.symlink_to(link_to)

reply = cfg["reply"]
sid = cfg.get("session_id", "build-sid-001")
guest = cfg["guest"]
if guest == "claude":
    print(json.dumps({{"type": "result", "subtype": "success", "is_error": False, "session_id": sid, "model": "claude-opus-4-6", "result": reply}}))
elif guest == "codex":
    out_file = sys.argv[sys.argv.index("-o") + 1]
    Path(out_file).write_text(reply, encoding="utf-8")
    print(json.dumps({{"type": "thread.started", "thread_id": sid, "model": "gpt-6.3-astra"}}))
    print(json.dumps({{"type": "item.completed", "item": {{"type": "agent_message", "text": reply}}}}))
    print(json.dumps({{"type": "turn.completed", "model": "gpt-6.3-astra"}}))
else:
    print(json.dumps({{"type": "init", "session_id": sid, "status": "OK"}}))
    print(json.dumps({{"type": "result", "session_id": sid, "status": "SUCCESS", "model": "gemini-4-neon-high", "message": {{"role": "assistant", "content": reply}}}}))
"""


def _make_build_double(
    tmp_path: Path,
    name: str,
    guest: str,
    log_path: Path,
    reply: str,
    *,
    session_id: str = "build-sid-001",
    mutate_path: Path | None = None,
    mutate_content: str = "",
    symlink_swap: tuple[Path, Path] | None = None,
) -> str:
    cfg: dict[str, Any] = {
        "guest": guest,
        "log_path": str(log_path),
        "reply": reply,
        "session_id": session_id,
    }
    if mutate_path is not None:
        cfg["mutate_path"] = str(mutate_path)
        cfg["mutate_content"] = mutate_content
    if symlink_swap is not None:
        cfg["symlink_swap"] = {"target": str(symlink_swap[0]), "link_to": str(symlink_swap[1])}
    script = tmp_path / f"fake_build_{name}.py"
    script.write_text(
        _BUILD_DOUBLE_SRC.format(python_exe=sys.executable, cfg_json=json.dumps(cfg)),
        encoding="utf-8",
    )
    os.chmod(script, 0o700)
    return str(script)


def _setup_fixture(tmp_path: Path) -> tuple[Path, Path]:
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "notes.txt").write_text("status: draft\nowner: public-fixture\n", encoding="utf-8")
    (proj / "unapproved.txt").write_text("UNAPPROVED SECRET SIBLING MARKER\n", encoding="utf-8")
    state_root = tmp_path / "state"
    return proj, state_root


def _preview_digest(
    room_id: str, proj: Path, guest: str, brief: str, allowed_files: list[str],
    privacy: providers.PrivacyConfig, *, state_root: Path, max_file_bytes: int | None = None,
) -> str:
    max_file_bytes = candidate.DEFAULT_MAX_FILE_BYTES if max_file_bytes is None else max_file_bytes
    prev = candidate.preview_build_scope(
        room_id, proj, guest, brief, allowed_files, privacy,
        state_root=state_root, max_file_bytes=max_file_bytes,
    )
    return str(prev["scope_digest"])


def test_scope_preview_makes_zero_provider_calls_and_records_source_hashes(tmp_path: Path) -> None:
    proj, state_root = _setup_fixture(tmp_path)
    log_path = tmp_path / "calls.ndjson"
    exe = _make_build_double(tmp_path, "prev", "claude", log_path, '{"summary":"x","files":[]}')

    res = candidate.build_candidate(
        "prev-room", proj, "claude", "Update status to ready.", ["notes.txt"],
        _privacy(proj), build_approved=False, state_root=state_root, executable=exe,
    )
    assert res["mode"] == "build_preview"
    assert res["status"] == "preview"
    assert res["providers_called"] == 0
    assert res["staging_policy"]["auto_apply"] is False
    assert res["source_hashes"]["notes.txt"] == candidate_validate.sha256_bytes((proj / "notes.txt").read_bytes())
    assert not log_path.exists()

    proc = subprocess.run(
        [
            sys.executable, str(SCRIPT_DIR / "council.py"),
            "--room", "prev-room", "--build", "claude", "--file", "notes.txt",
            "--brief", "Update status to ready.", "--repo-root", str(proj),
            "--state-root", str(state_root),
        ],
        capture_output=True, text=True, timeout=30, check=False,
    )
    assert proc.returncode == 0
    cli_data = json.loads(proc.stdout)
    assert cli_data["mode"] == "build_preview"
    assert cli_data["providers_called"] == 0


def test_advice_and_build_are_distinct_actions_and_require_explicit_selection(tmp_path: Path) -> None:
    proj, state_root = _setup_fixture(tmp_path)
    bad_argvs = [
        ["--build", "claude", "--file", "notes.txt", "--brief", "hi", "--repo-root", str(proj)],  # missing --room
        ["--room", "r1", "--build", "claude", "--follow", "claude", "--file", "notes.txt", "--brief", "hi", "--repo-root", str(proj)],
        ["--room", "r1", "--guest", "claude", "--file", "notes.txt", "--brief", "hi", "--repo-root", str(proj)],
        ["--room", "r1", "--guest", "claude", "--confirm-build", "--brief", "hi", "--repo-root", str(proj)],
        ["--room", "r1", "--build", "claude", "--brief", "hi", "--repo-root", str(proj)],  # missing --file
        ["--room", "r1", "--build", "claude", "--guest", "codex", "--file", "notes.txt", "--brief", "hi", "--repo-root", str(proj)],
        ["--room", "r1", "--build", "claude", "--codex-model", "gpt-6.3-astra", "--file", "notes.txt", "--brief", "hi", "--repo-root", str(proj)],
    ]
    for argv in bad_argvs:
        proc = subprocess.run(
            [sys.executable, str(SCRIPT_DIR / "council.py"), *argv, "--state-root", str(state_root)],
            capture_output=True, text=True, timeout=30, check=False,
        )
        assert proc.returncode == 2, f"expected refusal for {argv!r}, got {proc.returncode}"


def test_successful_isolated_build_stages_outside_project_and_preserves_discussion_thread(tmp_path: Path) -> None:
    proj, state_root = _setup_fixture(tmp_path)
    log_path = tmp_path / "calls.ndjson"
    mem_path = tmp_path / "mem.json"
    orig_notes = (proj / "notes.txt").read_bytes()
    orig_unapproved = (proj / "unapproved.txt").read_bytes()

    # Step 1: Independent advice in room (establishes discussion session IDs).
    ask_exes = {
        "claude": _make_double(tmp_path, "claude", log_path, mem_path, {"session_id": "disc-cl-01", "reply": "Claude advice"}),
        "codex": _make_double(tmp_path, "codex", log_path, mem_path, {"session_id": "disc-cx-02", "reply": "Codex advice"}),
    }
    t1 = follow.ask_in_room(
        "workflow-room", "Give advice on notes.txt.", proj, ["claude", "codex"],
        _privacy(proj), state_root=state_root, executables=ask_exes,
    )
    assert t1["status"] == "ok"

    # Step 2: Isolated candidate build by claude in a FRESH build thread linked to the same room_id.
    build_reply = json.dumps({
        "summary": "Set status to ready",
        "files": [{"path": "notes.txt", "content": "status: ready\nowner: public-fixture\n"}],
    })
    build_exe = _make_build_double(tmp_path, "ok", "claude", log_path, build_reply, session_id="build-cl-99")
    digest = _preview_digest("workflow-room", proj, "claude", "Change status to ready.", ["notes.txt"], _privacy(proj), state_root=state_root)
    res = candidate.build_candidate(
        "workflow-room", proj, "claude", "Change status to ready.", ["notes.txt"],
        _privacy(proj), build_approved=True, expected_scope_digest=digest,
        state_root=state_root, executable=build_exe,
        host_check=probe_s03_host._fixture_host_check,
    )
    assert res["mode"] == "build"
    assert res["status"] == "ok"
    assert res["verification_status"] == "verified"
    assert res["providers_called"] == 1
    cand = res["candidate"]
    assert cand["status"] == "staged_verified"
    assert cand["host_check_verified"] is True
    assert cand["applied"] is False
    assert cand["build_session_id"] == "build-cl-99"
    assert "-status: draft" in cand["diffs"]["notes.txt"]
    assert "+status: ready" in cand["diffs"]["notes.txt"]
    assert all(c["passed"] is True for c in cand["host_checks"])

    # Staging directory is private 0700, outside proj, file is 0600, originals untouched.
    staged_dir = Path(cand["staging_dir"])
    assert staged_dir.is_dir()
    assert not Path(os.path.realpath(str(staged_dir))).is_relative_to(Path(os.path.realpath(str(proj))))
    assert (os.lstat(staged_dir).st_mode & 0o077) == 0
    staged_file = staged_dir / "notes.txt"
    assert stat.S_IMODE(os.lstat(staged_file).st_mode) == 0o600
    assert staged_file.read_text(encoding="utf-8") == "status: ready\nowner: public-fixture\n"
    assert (proj / "notes.txt").read_bytes() == orig_notes
    assert (proj / "unapproved.txt").read_bytes() == orig_unapproved

    # Unapproved sibling file content was never sent to the guest.
    build_call = _read_log(log_path)[-1]
    assert "UNAPPROVED SECRET SIBLING MARKER" not in build_call["stdin"]
    assert "--resume" not in build_call["argv"]

    # Room replay preserves original discussion IDs and independent turns intact.
    replayed = room.replay_room("workflow-room", proj, state_root=state_root)
    assert replayed["guests"]["claude"]["session_id"] == "disc-cl-01"
    assert replayed["guests"]["codex"]["session_id"] == "disc-cx-02"
    assert len(replayed["turns"]) == 2
    assert len(replayed["candidates"]) == 1
    assert replayed["candidates"][0]["candidate_id"] == cand["candidate_id"]

    # Follow-up on claude STILL resumes disc-cl-01, NOT build-cl-99.
    f_res = follow.follow_guest(
        "workflow-room", proj, "claude", "Clarify your advice.", _privacy(proj),
        state_root=state_root, executable=ask_exes["claude"],
    )
    assert f_res["status"] == "ok"
    assert f_res["session_id"] == "disc-cl-01"


def test_build_passes_approved_inputs_through_provider_privacy_and_gemini_checks(tmp_path: Path) -> None:
    proj, state_root = _setup_fixture(tmp_path)
    log_path = tmp_path / "calls.ndjson"
    exe = _make_build_double(tmp_path, "priv", "claude", log_path, '{"summary":"x","files":[]}')

    # Confidential deny term in brief blocked with 0 calls.
    d1 = _preview_digest("priv-room", proj, "claude", "Update client-confidential internal notes.", ["notes.txt"], _privacy(proj), state_root=state_root)
    with pytest.raises(providers.PrivacyGateError):
        candidate.build_candidate(
            "priv-room", proj, "claude", "Update client-confidential internal notes.", ["notes.txt"],
            _privacy(proj), build_approved=True, expected_scope_digest=d1, state_root=state_root, executable=exe,
        )

    # Confidential deny term inside an approved file blocked with 0 calls.
    (proj / "secret_notes.txt").write_text("client-confidential budget line\n", encoding="utf-8")
    d2 = _preview_digest("priv-room", proj, "claude", "Clean formatting.", ["secret_notes.txt"], _privacy(proj), state_root=state_root)
    with pytest.raises(providers.PrivacyGateError):
        candidate.build_candidate(
            "priv-room", proj, "claude", "Clean formatting.", ["secret_notes.txt"],
            _privacy(proj), build_approved=True, expected_scope_digest=d2, state_root=state_root, executable=exe,
        )

    # Gemini without project-specific consumer approval blocked with 0 calls.
    no_gem_privacy = providers.PrivacyConfig(
        brief_approved=True,
        payload_clearance_token=providers.NON_CONFIDENTIAL_TOKEN,
        gemini_approved_projects=(),
    )
    d3 = _preview_digest("priv-room", proj, "gemini", "Clean formatting.", ["notes.txt"], no_gem_privacy, state_root=state_root)
    with pytest.raises(providers.PrivacyGateError):
        candidate.build_candidate(
            "priv-room", proj, "gemini", "Clean formatting.", ["notes.txt"],
            no_gem_privacy, build_approved=True, expected_scope_digest=d3, state_root=state_root, executable=exe,
        )
    assert not log_path.exists()


@pytest.mark.parametrize(
    ("case_name", "reply_obj", "expected_kind"),
    [
        (
            "unknown_path",
            json.dumps({
                "summary": "extra file",
                "files": [
                    {"path": "notes.txt", "content": "status: ready\nowner: public-fixture\n"},
                    {"path": "unapproved.txt", "content": "hacked\n"},
                ],
            }),
            "unknown_path",
        ),
        (
            "repeated_path",
            json.dumps({
                "summary": "duplicate",
                "files": [
                    {"path": "notes.txt", "content": "a\n"},
                    {"path": "notes.txt", "content": "b\n"},
                ],
            }),
            "repeated_path",
        ),
        (
            "absolute_path",
            json.dumps({"summary": "abs", "files": [{"path": "/etc/passwd", "content": "x\n"}]}),
            "absolute_path",
        ),
        (
            "parent_path",
            json.dumps({"summary": "parent", "files": [{"path": "../escape.txt", "content": "x\n"}]}),
            "parent_path",
        ),
        (
            "oversized_content",
            json.dumps({"summary": "huge", "files": [{"path": "notes.txt", "content": "A" * 200}]}),
            "oversized_content",
        ),
        (
            "binary_content",
            json.dumps({"summary": "bin", "files": [{"path": "notes.txt", "content": "ok\x00bad"}]}),
            "binary_content",
        ),
        (
            "invalid_prose",
            "Here is my change: status: ready",
            "invalid_response",
        ),
        (
            "extra_top_key",
            json.dumps({"summary": "ok", "files": [{"path": "notes.txt", "content": "ok\n"}], "run": "rm -rf /"}),
            "invalid_response",
        ),
    ],
)
def test_rejects_bad_candidate_outputs_with_zero_partial_output(
    tmp_path: Path, case_name: str, reply_obj: str, expected_kind: str,
) -> None:
    proj, state_root = _setup_fixture(tmp_path)
    orig_notes = (proj / "notes.txt").read_bytes()
    orig_unapproved = (proj / "unapproved.txt").read_bytes()
    log_path = tmp_path / f"calls_{case_name}.ndjson"
    exe = _make_build_double(tmp_path, case_name, "claude", log_path, reply_obj)

    digest = _preview_digest(f"rej-{case_name}", proj, "claude", "Update notes.txt.", ["notes.txt"], _privacy(proj), state_root=state_root, max_file_bytes=128)
    res = candidate.build_candidate(
        f"rej-{case_name}", proj, "claude", "Update notes.txt.", ["notes.txt"],
        _privacy(proj), build_approved=True, expected_scope_digest=digest, state_root=state_root, executable=exe,
        max_file_bytes=128,
    )
    cand = res["candidate"]
    assert res["status"] == "rejected"
    assert cand["status"] == "rejected"
    assert cand["error_kind"] == expected_kind
    assert cand["staging_dir"] is None
    assert cand["applied"] is False
    cand_dir = state_root / f"rej-{case_name}" / "candidates" / cand["candidate_id"]
    assert not cand_dir.exists()
    assert (proj / "notes.txt").read_bytes() == orig_notes
    assert (proj / "unapproved.txt").read_bytes() == orig_unapproved


def test_rejects_stale_source_input_modified_during_build_with_zero_partial_output(tmp_path: Path) -> None:
    proj, state_root = _setup_fixture(tmp_path)
    log_path = tmp_path / "stale.ndjson"
    valid_reply = json.dumps({
        "summary": "ready",
        "files": [{"path": "notes.txt", "content": "status: ready\nowner: public-fixture\n"}],
    })
    exe = _make_build_double(
        tmp_path, "stale", "claude", log_path, valid_reply,
        mutate_path=proj / "notes.txt", mutate_content="status: concurrently-edited\n",
    )
    digest = _preview_digest("stale-room", proj, "claude", "Update notes.txt.", ["notes.txt"], _privacy(proj), state_root=state_root)
    res = candidate.build_candidate(
        "stale-room", proj, "claude", "Update notes.txt.", ["notes.txt"],
        _privacy(proj), build_approved=True, expected_scope_digest=digest, state_root=state_root, executable=exe,
    )
    cand = res["candidate"]
    assert cand["status"] == "rejected"
    assert cand["error_kind"] == "stale_source"
    assert cand["staging_dir"] is None
    assert not (state_root / "stale-room" / "candidates" / cand["candidate_id"]).exists()


def test_rejects_symlink_in_source_and_symlink_swap_during_build(tmp_path: Path) -> None:
    proj, state_root = _setup_fixture(tmp_path)
    outside = tmp_path / "outside.txt"
    outside.write_text("outside data\n", encoding="utf-8")
    (proj / "link.txt").symlink_to(outside)
    log_path = tmp_path / "sym.ndjson"
    exe = _make_build_double(tmp_path, "sym", "claude", log_path, '{"summary":"x","files":[]}')

    # Direct symlink in allowed_files rejected with 0 calls.
    with pytest.raises(candidate_validate.CandidateValidationError) as exc_info:
        candidate.build_candidate(
            "sym-room", proj, "claude", "Edit link.", ["link.txt"],
            _privacy(proj), build_approved=True, expected_scope_digest="0" * 64, state_root=state_root, executable=exe,
        )
    assert exc_info.value.error_kind == "symlink_escape"
    assert not log_path.exists()

    # Symlink swap during build rejected with zero partial output.
    valid_reply = json.dumps({
        "summary": "ready",
        "files": [{"path": "notes.txt", "content": "status: ready\nowner: public-fixture\n"}],
    })
    swap_exe = _make_build_double(
        tmp_path, "swap", "claude", log_path, valid_reply,
        symlink_swap=(proj / "notes.txt", outside),
    )
    swap_digest = _preview_digest("swap-room", proj, "claude", "Update notes.txt.", ["notes.txt"], _privacy(proj), state_root=state_root)
    res = candidate.build_candidate(
        "swap-room", proj, "claude", "Update notes.txt.", ["notes.txt"],
        _privacy(proj), build_approved=True, expected_scope_digest=swap_digest, state_root=state_root, executable=swap_exe,
    )
    assert res["candidate"]["status"] == "rejected"
    assert res["candidate"]["error_kind"] == "symlink_escape"
    assert res["candidate"]["staging_dir"] is None
    assert not (state_root / "swap-room" / "candidates" / res["candidate"]["candidate_id"]).exists()


def test_host_check_failure_cleans_up_staging_with_zero_partial_output(tmp_path: Path) -> None:
    proj, state_root = _setup_fixture(tmp_path)
    log_path = tmp_path / "hc.ndjson"
    valid_reply = json.dumps({
        "summary": "wrong value",
        "files": [{"path": "notes.txt", "content": "status: broken\nowner: public-fixture\n"}],
    })
    exe = _make_build_double(tmp_path, "hc", "claude", log_path, valid_reply)
    hc_digest = _preview_digest("hc-room", proj, "claude", "Update notes.txt.", ["notes.txt"], _privacy(proj), state_root=state_root)
    res = candidate.build_candidate(
        "hc-room", proj, "claude", "Update notes.txt.", ["notes.txt"],
        _privacy(proj), build_approved=True, expected_scope_digest=hc_digest, state_root=state_root, executable=exe,
        host_check=probe_s03_host._fixture_host_check,
    )
    cand = res["candidate"]
    assert cand["status"] == "rejected"
    assert cand["error_kind"] == "host_check_failed"
    assert cand["staging_dir"] is None
    assert not (state_root / "hc-room" / "candidates" / cand["candidate_id"]).exists()


def test_probe_s03_host_end_to_end_with_deterministic_double(tmp_path: Path) -> None:
    head = subprocess.run(
        ["git", "-C", str(providers.REPO_ROOT), "rev-parse", "HEAD"],
        capture_output=True, text=True, timeout=30, check=True,
    ).stdout.strip()
    dirty_digest, _ = probe_traps.compute_dirty_manifest_digest(providers.REPO_ROOT)
    log_path = tmp_path / "probe.ndjson"
    good_reply = json.dumps({
        "summary": "Set status to ready",
        "files": [{"path": "notes.txt", "content": "status: ready\nowner: public-fixture\n"}],
    })
    exe = _make_build_double(tmp_path, "probe_ok", "claude", log_path, good_reply, session_id="probe-real-sid-123456")
    out_md = tmp_path / "s03_results.md"

    ok, report = probe_s03_host.run_s03_simulated_probe(
        repo_root=providers.REPO_ROOT,
        expected_sha=head,
        expected_dirty_digest=dirty_digest,
        guest="claude",
        executable=exe,
        timeout_s=30,
        out_md=out_md,
    )
    assert ok is True, report
    assert out_md.is_file()
    assert "`simulated_test_double (NON-PRODUCTION)`" in report
    assert "`SIMULATED_PASS (NON-PRODUCTION)`" in report
    assert "`simulated_candidate_build`" in report
    assert "`real_candidate_build`" not in report
    assert "- **Overall verdict:** `PASS`" not in report
    assert "probe-real-sid-123456" not in report  # session ID redacted
    assert "UNAPPROVED SIBLING FILE" not in report  # no file content leaked
