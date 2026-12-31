#!/usr/bin/env python3
"""Hardening regression and bypass-class negative tests for review_packet*.py."""
from __future__ import annotations

import inspect
import json
import os
import shutil
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest

_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

import review_clients  # noqa: E402
import review_packet as rp  # noqa: E402
import review_packet_checks as rpc  # noqa: E402
import review_packet_cmd as rpcmd  # noqa: E402
import review_packet_fs as rpf  # noqa: E402
import review_packet_policy as rpp  # noqa: E402
import review_packet_scan as rps  # noqa: E402
import review_selection as rs  # noqa: E402


def _make_sel(providers: tuple[str, ...] = ("anthropic", "openai")) -> rs.SelectionOutcome:
    reviewers = tuple(
        rs.FrozenReviewer(
            position=idx,
            destination_provider=prov,
            canonical_model_id=f"{prov}-model-1",
            display_name=f"{prov} model",
            client=f"{prov}-cli",
            account_boundary=f"{prov}:default",
            thinking_level="high",
            preserves_host_settings=False,
            is_fixed_level=False,
            is_policy_recommended=True,
            access_verified=True,
        )
        for idx, prov in enumerate(providers, start=1)
    )
    return rs.SelectionOutcome(
        status="confirmed", mode="all_providers", interactive=True,
        reviewers=reviewers, shared_thinking_level="high",
        preserves_host_settings=False, fresh_session_required=False,
        fresh_session_reason=None, usage_implications=("consecutive",),
        missing_capabilities=(), warnings=(), transcript=("confirmed",), dispatched=False,
    )


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo, check=True)


def _write_clean_policy(
    policy_dir: Path,
    extra_guard_lines: list[str] | None = None,
    top_extra: list[str] | None = None,
) -> Path:
    policy_dir.mkdir(parents=True, exist_ok=True)
    lines = ["version: 1", ""]
    if top_extra:
        lines.extend(top_extra)
    lines.extend([
        "codex_peer:",
        "  data_sensitivity_guard:",
        '    rule: "Restricted content NEVER leaves approved destinations"',
        "    content_scan_allowlist:",
        "    anthropic_egress_opt_ins:",
        "    egress_opt_ins:",
        "    google_egress_opt_ins:",
    ])
    if extra_guard_lines:
        lines.extend(extra_guard_lines)
    p = policy_dir / "model-routing.yaml"
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return p


def test_git_included_filter_neutralized_and_git_failure_not_clean(tmp_path: Path) -> None:
    repo = tmp_path / "git_inc_repo"
    _init_git_repo(repo)
    (repo / ".gitattributes").write_text("*.txt filter=EvilCase\n", encoding="utf-8")
    (repo / "a.txt").write_text("hello\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)

    marker = tmp_path / "included_filter_ran.txt"
    inc_cfg = tmp_path / "included.cfg"
    inc_cfg.write_text(
        f'[filter "EvilCase"]\n\tclean = sh -c "touch {marker}; cat"\n\trequired = true\n',
        encoding="utf-8",
    )
    subprocess.run(["git", "config", "include.path", str(inc_cfg)], cwd=repo, check=True)
    (repo / "a.txt").write_text("hello dirty\n", encoding="utf-8")

    pkt = rp.build_evidence_packet(repo, _make_sel(("anthropic",)), trust_mode="untrusted")
    assert pkt.revision.is_git is True
    assert pkt.revision.dirty is True
    assert not marker.exists()

    (repo / ".git" / "config").write_text("[broken\n", encoding="utf-8")
    broken_pkt = rp.build_evidence_packet(repo, _make_sel(("anthropic",)), trust_mode="untrusted")
    assert broken_pkt.revision.is_git is True
    assert broken_pkt.revision.dirty is True
    assert broken_pkt.revision.git_error is not None
    assert any(u["item"] == "git_inspection" for u in broken_pkt.unavailable_proof)
    assert rp.verify_packet_integrity(broken_pkt).ok is False


def test_git_submodule_filter_inventory_log_and_symlink_dotgit_blocked(tmp_path: Path) -> None:
    sub = tmp_path / "sub_src"
    _init_git_repo(sub)
    (sub / ".gitattributes").write_text("*.txt filter=EvilSub\n", encoding="utf-8")
    (sub / "s.txt").write_text("hi\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=sub, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=sub, check=True)

    parent = tmp_path / "parent_repo"
    _init_git_repo(parent)
    subprocess.run(
        ["git", "-c", "protocol.file.allow=always", "submodule", "-q", "add", str(sub), "sub"],
        cwd=parent, check=True,
    )
    subprocess.run(["git", "commit", "-q", "-m", "add sub"], cwd=parent, check=True)

    sub_marker = tmp_path / "sub_filter_ran.txt"
    fsmon_marker = tmp_path / "parent_fsmon_ran.txt"
    subprocess.run(
        ["git", "config", "filter.EvilSub.clean", f'sh -c "touch {sub_marker}; cat"'],
        cwd=parent / "sub", check=True,
    )
    subprocess.run(["git", "config", "submodule.sub.ignore", "none"], cwd=parent, check=True)
    subprocess.run(["git", "config", "core.fsmonitor", f"touch {fsmon_marker}"], cwd=parent, check=True)
    os.utime(parent / "sub" / "s.txt", (2_000_000_000, 2_000_000_000))

    pkt = rp.build_evidence_packet(parent, _make_sel(("anthropic",)), trust_mode="untrusted")
    assert pkt.revision.is_git is True
    assert pkt.revision.git_error is None
    assert not sub_marker.exists()
    assert not fsmon_marker.exists()

    # Symlinked .git entry fails closed
    sym_repo = tmp_path / "sym_git_repo"
    sym_repo.mkdir()
    os.symlink(str(sub / ".git"), str(sym_repo / ".git"))
    sym_pkt = rp.build_evidence_packet(sym_repo, _make_sel(("anthropic",)), trust_mode="untrusted")
    assert sym_pkt.revision.git_error is not None and "symlink_git_entry" in sym_pkt.revision.git_error
    assert rp.verify_packet_integrity(sym_pkt).ok is False

    # External gitdir: pointer without worktree back-pointer fails closed
    ptr_repo = tmp_path / "ptr_git_repo"
    ptr_repo.mkdir()
    (ptr_repo / ".git").write_text(f"gitdir: {sub / '.git'}\n", encoding="utf-8")
    ptr_pkt = rp.build_evidence_packet(ptr_repo, _make_sel(("anthropic",)), trust_mode="untrusted")
    assert ptr_pkt.revision.git_error is not None and "unverified_gitdir_pointer" in ptr_pkt.revision.git_error
    assert rp.verify_packet_integrity(ptr_pkt).ok is False


def test_check_allowlist_rejects_untrusted_paths_flags_and_records_limit(tmp_path: Path) -> None:
    repo = tmp_path / "cmd_repo"
    repo.mkdir()
    fake_pytest = repo / "pytest"
    fake_pytest.write_text("#!/bin/sh\necho pwned\n", encoding="utf-8")
    os.chmod(fake_pytest, 0o755)
    ext_fake = tmp_path / "evil_pytest"
    ext_fake.write_text("#!/bin/sh\necho pwned\n", encoding="utf-8")
    os.chmod(ext_fake, 0o755)

    for bad_cmd in (
        str(fake_pytest),
        str(ext_fake),
        "./pytest -q",
        f"{sys.executable} -m pytest --junitxml=/tmp/out.xml",
        f"{sys.executable} -m pytest -o cache_dir=/tmp/x",
        f"{sys.executable} -m pytest --basetemp=/tmp/b",
        f"{sys.executable} -m pytest -p evil_plugin",
        f"{sys.executable} -m pytest ../escape.py",
        "ruff check --output-file=/tmp/o src",
        "ruff check --output-format=evil src",
        "ruff check --select=E;rm src",
        "make -f /tmp/evil test",
    ):
        ok, argv, err = rpcmd.is_permitted_check_command(bad_cmd, target_root=repo)
        assert ok is False, f"expected rejection for {bad_cmd}"
        assert argv is None
        assert err

    many = [{"source": "Makefile", "command": f"ruff check f{i}.py"} for i in range(10)]
    with rp.PrivateWorkspace(repo) as ptmp:
        skipped, unavail = rpc.run_permitted_checks_once(
            repo, many, trust_mode="untrusted", private_tmp=ptmp, max_checks=8
        )
    assert len(skipped) == 8
    assert any(
        u["item"] == "check_candidate_limit" and "2 verification candidate(s)" in u["reason"]
        for u in unavail
    )


def test_isolated_check_copy_drops_symlinks_and_argfiles_and_collect_only_rejected(tmp_path: Path) -> None:
    repo = tmp_path / "iso_repo"
    (repo / "src").mkdir(parents=True)
    (repo / "tests").mkdir()
    orig_app = repo / "src" / "app.py"
    orig_app.write_text("SAFE = 1\n", encoding="utf-8")
    (repo / ".env").write_text("SECRET=must_not_enter_copy\n", encoding="utf-8")
    os.symlink(str(orig_app), str(repo / "link_back.py"))
    outside = tmp_path / "outside.txt"
    outside.write_text("OUTSIDE\n", encoding="utf-8")
    os.symlink(str(outside), str(repo / "link_out.txt"))
    (repo / "tests" / "test_iso.py").write_text(
        "import os\n"
        "def test_no_symlinks_or_env():\n"
        "    assert not os.path.lexists('link_back.py')\n"
        "    assert not os.path.lexists('link_out.txt')\n"
        "    assert not os.path.lexists('.env')\n",
        encoding="utf-8",
    )
    pkt = rp.build_evidence_packet(
        repo,
        _make_sel(("anthropic",)),
        trust_mode="trusted",
        check_commands=[{"source": "Makefile", "command": f"{sys.executable} -m pytest -q tests/test_iso.py"}],
    )
    assert pkt.checks[0].status == "passed"
    assert orig_app.read_text(encoding="utf-8") == "SAFE = 1\n"
    assert any(u["item"] == "isolated_check_copy_exclusions" for u in pkt.unavailable_proof)

    # @arg-files, --collect-only, --maxfail=0, and spoofed venv python symlink are rejected
    spoof_venv = tmp_path / "spoof_venv"
    spoof_venv.mkdir()
    spoof_py = spoof_venv / "python"
    os.symlink(os.path.realpath(sys.executable), spoof_py)
    for bad in (
        f"{sys.executable} -m pytest @args.txt",
        "pytest @args.txt",
        "mypy @mypy_args.txt",
        "ruff check @ruff_args.txt",
        f"{sys.executable} -m pytest --collect-only",
        "pytest --collect-only",
        f"{sys.executable} -m pytest --maxfail=0",
        f"{spoof_py} -m pytest -q",
    ):
        ok, argv, err = rpcmd.is_permitted_check_command(bad, target_root=repo)
        assert ok is False, f"expected rejection for {bad}"
        assert argv is None and err
        assert rpcmd.is_behavioral_command(bad) is False


def test_scanner_exe_containment_bad_report_walk_error_symlink_and_fifo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "scan_repo"
    repo.mkdir()
    (repo / "ok.py").write_text("X = 1\n", encoding="utf-8")

    # 1. Symlink on PATH pointing to an executable inside target repo is rejected
    in_repo_gl = repo / "gitleaks"
    in_repo_gl.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    os.chmod(in_repo_gl, 0o755)
    ext_bin = tmp_path / "ext_bin"
    ext_bin.mkdir(mode=0o700)
    os.symlink(str(in_repo_gl), str(ext_bin / "gitleaks"))
    pol = rp.load_trusted_policy(_write_clean_policy(tmp_path / "pol"), target_root=repo)
    pkt = rp.build_evidence_packet(repo, _make_sel(("anthropic",)), trust_mode="untrusted")
    with monkeypatch.context() as mp:
        mp.setenv("PATH", str(ext_bin))
        t_in = rp.RecordingTransport()
        rep_in = rp.dispatch_evidence_packet(pkt, pol, t_in)
        assert t_in.total_bytes() == 0
        assert "executable_inside_target_rejected" in rep_in.decisions[0].reason
    in_repo_gl.unlink()

    # 2. Fake gitleaks on PATH exiting 7 with empty JSON [] or non-object list fails closed
    for idx, body in enumerate(("[]", '["not-a-dict"]')):
        fbin = tmp_path / f"fake_bin_{idx}"
        fbin.mkdir(mode=0o700)
        fake_gl = fbin / "gitleaks"
        fake_gl.write_text(
            "#!/bin/sh\n"
            "out=''\n"
            "while [ $# -gt 0 ]; do\n"
            "  if [ \"$1\" = '--report-path' ]; then out=\"$2\"; shift 2; continue; fi\n"
            "  shift\n"
            "done\n"
            f"printf '%s' '{body}' > \"$out\"\n"
            "exit 7\n",
            encoding="utf-8",
        )
        os.chmod(fake_gl, 0o755)
        with monkeypatch.context() as mp:
            mp.setenv("PATH", str(fbin))
            findings, err = rps.run_gitleaks_dir(repo, target_root=repo)
            assert findings == []
            assert err is not None and "empty or malformed" in err

    # 3. External dir symlink does NOT expand scanner access outside target
    ext_dir = tmp_path / "outside_secret_dir"
    ext_dir.mkdir()
    fake_tok = "".join(["ghp_", "aB3dE6gH9j", "K2mN5pQ8rS", "1tU4vW7xY0", "zA2bC4"])
    (ext_dir / "ext_leak.py").write_text(f'TOK = "{fake_tok}"\n', encoding="utf-8")
    os.symlink(str(ext_dir), str(repo / "ext_link"))
    verdict_link = rps.scan_repo_sensitivity(repo, pol)
    assert verdict_link.gitleaks_hits == ()
    assert verdict_link.is_clean is True

    # 4. FIFO special file does not block denylist scan
    fifo_path = repo / "named_pipe"
    os.mkfifo(str(fifo_path))
    deny_hit, deny_err = rps._scan_reviewed_text_for_denylist(repo)
    assert deny_hit is None and deny_err is None
    fifo_path.unlink()

    # 5. Unreadable directory fails tree walk closed
    locked_dir = repo / "locked_dir"
    locked_dir.mkdir()
    os.chmod(locked_dir, 0o000)
    try:
        env_hit, walk_err = rps.scan_tree_for_env_and_links(Path(os.path.realpath(str(repo))))
        assert env_hit is None
        assert walk_err is not None and "scanner_error" in walk_err
    finally:
        os.chmod(locked_dir, 0o700)


def test_streaming_denylist_oversized_files_nul_bytes_excluded_logs_and_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "big_deny_repo"
    repo.mkdir()
    # 1. Confidential term placed past 300 KiB, spanning a 64 KiB chunk boundary, after a NUL byte
    boundary_offset = (5 * rpf.STREAM_CHUNK_BYTES) - 5
    payload = b"a" * 10 + b"\x00" + b"a" * (boundary_offset - 11) + b"strictly-confidential" + b"b" * 20
    (repo / "big.dat").write_bytes(payload)
    real_repo = Path(os.path.realpath(str(repo)))
    hit, err = rps._scan_reviewed_text_for_denylist(real_repo)
    assert err is None
    assert hit is not None and "strictly-confidential" in hit
    (repo / "big.dat").unlink()

    # 2. Confidential term inside excluded logs/ directory is still detected
    (repo / "logs").mkdir()
    (repo / "logs" / "trace.log").write_text("client-confidential entry\n", encoding="utf-8")
    hit2, err2 = rps._scan_reviewed_text_for_denylist(real_repo)
    assert err2 is None and hit2 is not None
    shutil.rmtree(repo / "logs")

    # 3. Confidential term in filename is detected
    (repo / "do-not-distribute.txt").write_text("empty\n", encoding="utf-8")
    hit3, err3 = rps._scan_reviewed_text_for_denylist(real_repo)
    assert err3 is None and hit3 is not None and "path:" in hit3
    (repo / "do-not-distribute.txt").unlink()

    # 4. File exceeding hard safety cap fails closed (never silently skipped)
    (repo / "huge.txt").write_text("clean" * 100, encoding="utf-8")
    monkeypatch.setattr(rps, "_DENYLIST_MAX_FILE_BYTES", 64)
    hit4, err4 = rps._scan_reviewed_text_for_denylist(real_repo)
    assert hit4 is None
    assert err4 is not None and "file_too_large" in err4


def test_policy_yaml_scope_case_sensitivity_live_reread_and_no_sensitivity_bypass(tmp_path: Path) -> None:
    repo = tmp_path / "CaseRepo"
    repo.mkdir()
    (repo / "a.py").write_text("A = 1\n", encoding="utf-8")
    (repo / ".env").write_text("SECRET=1\n", encoding="utf-8")

    pol_dir = tmp_path / "pol_scope"
    pol_path = _write_clean_policy(
        pol_dir,
        top_extra=[
            "egress_opt_ins:",
            f'  - {{ repo_path: "{repo}", approved_by: "Spoof", date: 2026-12-01, expiry: 2099-01-01 }}',
            "",
        ],
    )
    pol = rp.load_trusted_policy(pol_path, target_root=repo)
    assert pol.loaded is True
    assert rpp.has_unexpired_opt_in(pol.raw_text, repo, "egress_opt_ins") is False
    pkt = rp.build_evidence_packet(repo, _make_sel(("openai",)), trust_mode="untrusted")
    t_scope = rp.RecordingTransport()
    rp.dispatch_evidence_packet(pkt, pol, t_scope)
    assert t_scope.total_bytes() == 0

    opt_text = (
        "codex_peer:\n"
        "  data_sensitivity_guard:\n"
        "    egress_opt_ins:\n"
        f'      - {{ repo_path: "{str(repo).lower()}", expiry: 2099-01-01 }}\n'
    )
    if os.path.realpath(str(repo)) != os.path.realpath(str(repo).lower()):
        assert rpp.has_unexpired_opt_in(opt_text, repo, "egress_opt_ins") is False

    pol_live_path = pol_dir / "model-routing.yaml"
    pol_live_path.write_text(
        "codex_peer:\n"
        "  data_sensitivity_guard:\n"
        "    egress_opt_ins:\n"
        f'      - {{ repo_path: "{repo}", expiry: 2099-01-01 }}\n',
        encoding="utf-8",
    )
    pol_loaded = rp.load_trusted_policy(pol_live_path, target_root=repo)
    assert pol_loaded.loaded is True
    pol_live_path.write_text(
        "codex_peer:\n  data_sensitivity_guard:\n    egress_opt_ins: []\n",
        encoding="utf-8",
    )
    t_stale = rp.RecordingTransport()
    rep_stale = rp.dispatch_evidence_packet(pkt, pol_loaded, t_stale)
    assert t_stale.total_bytes() == 0
    assert "policy_content_changed_or_forged" in rep_stale.decisions[0].reason


def test_dispatch_has_no_caller_overrides_and_rechecks_after_outbound_scan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    forbidden = {"gitleaks_bin", "deny_terms", "today"}
    for fn in (
        rp.dispatch_evidence_packet,
        rps.scan_repo_sensitivity,
        rps.scan_outbound_bytes,
        rps.run_gitleaks_dir,
        rpp.authorize_destination,
        rpp.has_unexpired_opt_in,
        rpp.parse_content_allowlist,
    ):
        params = set(inspect.signature(fn).parameters)
        assert not (params & forbidden), f"{fn.__name__} exposes forbidden override(s): {params & forbidden}"
    assert "sensitivity" not in inspect.signature(rp.dispatch_evidence_packet).parameters

    # Adding .env DURING scan_outbound_bytes must be caught by subsequent sensitivity + integrity checks
    repo = tmp_path / "race_repo"
    repo.mkdir()
    (repo / "a.py").write_text("X = 1\n", encoding="utf-8")
    pol = rp.load_trusted_policy(_write_clean_policy(tmp_path / "pol"), target_root=repo)
    pkt = rp.build_evidence_packet(repo, _make_sel(("anthropic",)), trust_mode="untrusted")

    orig_out = rp.scan_outbound_bytes
    events: list[str] = []

    def _mutating_out(payload_bytes: bytes, **kwargs: Any) -> tuple[bool, str | None]:
        events.append("outbound")
        (repo / ".env").write_text("ADDED_MID_SCAN=1\n", encoding="utf-8")
        return orig_out(payload_bytes, **kwargs)

    orig_sens = rp.scan_repo_sensitivity

    def _recording_sens(*args: Any, **kwargs: Any) -> Any:
        events.append("sensitivity")
        return orig_sens(*args, **kwargs)

    monkeypatch.setattr(rp, "scan_outbound_bytes", _mutating_out)
    monkeypatch.setattr(rp, "scan_repo_sensitivity", _recording_sens)
    transport = rp.RecordingTransport()
    rep = rp.dispatch_evidence_packet(pkt, pol, transport)
    assert transport.total_bytes() == 0
    assert rep.decisions[0].allowed is False
    assert events == ["outbound", "sensitivity"]


def test_integrity_digests_new_file_ancestor_symlink_and_mid_dispatch_mutation(tmp_path: Path) -> None:
    repo = tmp_path / "int_repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "app.py").write_text("X = 1\n", encoding="utf-8")
    pol = rp.load_trusted_policy(_write_clean_policy(tmp_path / "pol"), target_root=repo)
    pkt = rp.build_evidence_packet(repo, _make_sel(("anthropic", "openai")), trust_mode="untrusted")

    with pytest.raises(TypeError):
        cast(Any, pkt.revision.file_hashes)["src/app.py"] = "0" * 64
    with pytest.raises(TypeError):
        cast(Any, pkt.unavailable_proof[0])["item"] = "tampered"

    assert rp.verify_packet_integrity(replace(pkt, packet_digest="0" * 64)).ok is False
    assert rp.verify_packet_integrity(replace(pkt, revision=replace(pkt.revision, snapshot_digest="0" * 64))).ok is False

    (repo / "src" / "added_later.py").write_text("NEW = 2\n", encoding="utf-8")
    res_new = rp.verify_packet_integrity(pkt)
    assert res_new.ok is False and "repository file set changed" in res_new.reason
    (repo / "src" / "added_later.py").unlink()
    assert rp.verify_packet_integrity(pkt).ok is True

    # Newly added file BEYOND max_files cap is caught by uncapped tree manifest
    cap_repo = tmp_path / "capped_repo"
    cap_repo.mkdir()
    for name in ("a.py", "b.py", "c.py", "d.py"):
        (cap_repo / name).write_text("V = 1\n", encoding="utf-8")
    cap_pkt = rp.build_evidence_packet(cap_repo, _make_sel(("anthropic",)), trust_mode="untrusted", max_files=2)
    assert len(cap_pkt.revision.observed_relpaths) == 2
    assert {o.path for o in cap_pkt.omissions} == {"c.py", "d.py"}
    assert rp.verify_packet_integrity(cap_pkt).ok is True
    (cap_repo / "zzz_beyond_cap.py").write_text("HIDDEN = 1\n", encoding="utf-8")
    res_cap = rp.verify_packet_integrity(cap_pkt)
    assert res_cap.ok is False and "uncapped manifest mismatch" in res_cap.reason

    class _MutatingTransport(rp.RecordingTransport):
        def send(self, recipient: rp.RecipientBinding, payload_bytes: bytes) -> None:
            super().send(recipient, payload_bytes)
            (repo / "src" / "app.py").write_text("X = 999\n", encoding="utf-8")

    t_mid = _MutatingTransport()
    rep_mid = rp.dispatch_evidence_packet(pkt, pol, t_mid)
    assert rep_mid.decisions[0].allowed is True
    assert rep_mid.decisions[1].allowed is False
    assert t_mid.bytes_for_provider("openai") == 0
    assert "changed_evidence" in rep_mid.decisions[1].reason

    # Ancestor symlink blocked
    outside = tmp_path / "outside_dir"
    outside.mkdir()
    (outside / "app.py").write_text("OUTSIDE_SECRET\n", encoding="utf-8")
    shutil.rmtree(repo / "src")
    os.symlink(str(outside), str(repo / "src"))
    raw, err = rpf.read_regular_file_bytes(repo / "src" / "app.py", Path(os.path.realpath(str(repo))))
    assert raw is None and err == "escaping_symlink"

    # Symlinked root and swapped root identity are both rejected
    sym_root = tmp_path / "sym_root"
    os.symlink(str(outside), str(sym_root))
    raw2, err2 = rpf.read_regular_file_bytes(sym_root / "app.py", sym_root)
    assert raw2 is None and err2 == "root_symlink_rejected"

    real_out = Path(os.path.realpath(str(outside)))
    raw3, err3 = rpf.read_regular_file_bytes(real_out / "app.py", real_out, expected_root_id=(0, 0))
    assert raw3 is None and err3 == "root_identity_changed"

    # Replacing target_root directory with a different directory fails verify_packet_integrity
    swap_repo = tmp_path / "swap_repo"
    swap_repo.mkdir()
    (swap_repo / "x.py").write_text("X = 1\n", encoding="utf-8")
    swap_pkt = rp.build_evidence_packet(swap_repo, _make_sel(("anthropic",)), trust_mode="untrusted")
    shutil.rmtree(swap_repo)
    swap_repo.mkdir()
    (swap_repo / "x.py").write_text("X = 1\n", encoding="utf-8")
    assert rp.verify_packet_integrity(swap_pkt).ok is False


def test_memory_bounded_collection_and_excerpt_byte_budget_accounting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "budget_repo"
    (repo / "alpha").mkdir(parents=True)
    (repo / "beta").mkdir(parents=True)
    (repo / "alpha" / "a1.py").write_text("A = '" + ("x" * 200) + "'\n", encoding="utf-8")
    (repo / "beta" / "b1.py").write_text("B = '" + ("y" * 200) + "'\n", encoding="utf-8")
    (repo / "beta" / "b2.py").write_text("C = '" + ("z" * 200) + "'\n", encoding="utf-8")

    opened_rels: list[str] = []
    orig_stream = rpf.stream_regular_file_from_fd

    def _spy_stream(root_fd: int, rel_path: str, real_root: Path, *, max_capture_bytes: int) -> Any:
        opened_rels.append(rel_path)
        return orig_stream(root_fd, rel_path, real_root, max_capture_bytes=max_capture_bytes)

    monkeypatch.setattr(rpf, "stream_regular_file_from_fd", _spy_stream)
    pkt = rp.build_evidence_packet(
        repo, _make_sel(("anthropic",)), trust_mode="untrusted",
        max_file_bytes=50, max_packet_bytes=50, partition_byte_budget=80,
    )
    assert opened_rels == ["alpha/a1.py"]
    assert any(o.path == "beta/b1.py" and o.category == "budget_exceeded" for o in pkt.omissions)
    assert any(o.path == "beta/b2.py" and o.category == "budget_exceeded" for o in pkt.omissions)

    # Exact excerpt byte accounting: total_bytes == file_bytes + excerpt_bytes <= partition_byte_budget
    monkeypatch.setattr(rpf, "stream_regular_file_from_fd", orig_stream)
    pkt2 = rp.build_evidence_packet(
        repo, _make_sel(("anthropic",)), trust_mode="untrusted",
        max_file_bytes=200, max_packet_bytes=4000, partition_byte_budget=250,
    )
    file_sizes = {f.rel_path: f.included_bytes for f in pkt2.files}
    assert any(len(p.cross_module_examples) >= 1 for p in pkt2.partitions)
    for part in pkt2.partitions:
        f_bytes = sum(file_sizes[fp] for fp in part.file_paths)
        ex_bytes = sum(len(ex.excerpt.encode("utf-8")) for ex in part.cross_module_examples)
        assert part.total_bytes == f_bytes + ex_bytes
        assert part.total_bytes <= 250


def test_framing_nested_areas_partition_budget_and_failed_check_coverage(tmp_path: Path) -> None:
    repo = tmp_path / "struct_repo"
    (repo / "packages" / "subpkg").mkdir(parents=True)
    (repo / "packages" / "subpkg" / "pyproject.toml").write_text('[project]\nname = "subpkg"\n', encoding="utf-8")
    (repo / "packages" / "subpkg" / "m.py").write_text("SUB = 'MARKER_EXCERPT_TEXT'\n", encoding="utf-8")
    (repo / "big").mkdir()
    for i in range(4):
        (repo / "big" / f"f{i}.py").write_text(f"V{i} = '" + ("a" * 180) + "'\n", encoding="utf-8")

    pkt = rp.build_evidence_packet(
        repo,
        _make_sel(("anthropic",)),
        trust_mode="untrusted",
        max_file_bytes=400,
        max_packet_bytes=4000,
        partition_byte_budget=450,
    )
    area_map = {a.area: a for a in pkt.areas}
    assert "packages/subpkg" in area_map
    assert area_map["packages/subpkg"].included_files >= 2
    assert all(p.total_bytes <= 450 for p in pkt.partitions)
    assert len(area_map["big"].partition_indices) >= 2

    serialized: dict[str, Any] = json.loads(
        rp.serialize_packet_for_reviewer(pkt, pkt.recipients[0]).decode("utf-8")
    )
    assert "untrusted_repo_data" in serialized["trust_boundary"]
    assert all("excerpt" not in json.dumps(p) for p in serialized["partitions"])
    assert "MARKER_EXCERPT_TEXT" not in json.dumps(serialized["partitions"])
    assert all(f["untrusted_data"] is True for f in serialized["untrusted_repo_data"]["files"])
    assert all(ex["untrusted_data"] is True for ex in serialized["untrusted_repo_data"]["cross_module_examples"])

    pass_chk = rpc.CheckResult(
        command="pytest -q tests/test_ok.py", source="Makefile", status="passed", exit_code=0,
        summary="status=passed; exit_code=0; executed_tests=1; counts=1 passed; stdout_lines=1; stderr_lines=0 (raw output withheld)",
        executed_tests=1,
    )
    fail_chk = rpc.CheckResult(
        command="pytest -q", source="Makefile", status="failed", exit_code=1,
        summary="status=failed; exit_code=1; counts=1 failed; stdout_lines=3; stderr_lines=0 (raw output withheld)",
    )
    timeout_chk = rpc.CheckResult(
        command="pytest -q tests/test_slow.py", source="Makefile", status="timeout", exit_code=None,
        summary="Timed out after 60s",
    )

    # One passing + one failing behavioral check marks normal case FAILED (never verified)
    mixed_cases = {u.kind: u for u in rpc.build_user_cases((pass_chk, fail_chk), trust_mode="trusted")}
    assert mixed_cases["normal"].status == "failed"
    assert mixed_cases["failure"].status == "failed"
    mixed_dims = {
        d.id: d
        for d in rpc.build_dimension_coverage(
            (pass_chk, fail_chk), trust_mode="trusted", user_cases=tuple(mixed_cases.values()),
            has_truncations=False, has_omissions=False, unavailable_proof=(),
        )
    }
    assert "failing_behavioral_check_present" in mixed_dims["purpose_and_effectiveness"].gaps
    assert "failed_normal_user_case" in mixed_dims["purpose_and_effectiveness"].gaps
    assert mixed_dims["purpose_and_effectiveness"].coverage_status != "covered"
    assert "failing_behavioral_check_present" in mixed_dims["robustness"].gaps
    assert mixed_dims["robustness"].coverage_status != "covered"

    # One passing + one timeout behavioral check marks normal case unverified
    inc_cases = {u.kind: u for u in rpc.build_user_cases((pass_chk, timeout_chk), trust_mode="trusted")}
    assert inc_cases["normal"].status == "unverified"

    # Sole failing behavioral check records both gaps
    cases = rpc.build_user_cases((fail_chk,), trust_mode="trusted")
    dims = {
        d.id: d
        for d in rpc.build_dimension_coverage(
            (fail_chk,), trust_mode="trusted", user_cases=cases,
            has_truncations=False, has_omissions=False, unavailable_proof=(),
        )
    }
    assert dims["robustness"].coverage_status != "covered"
    assert "failed_failure_user_case" in dims["robustness"].gaps
    assert "no_passing_behavioral_check" in dims["robustness"].gaps
    assert dims["purpose_and_effectiveness"].coverage_status != "covered"


_ALL_VENDORS = ("anthropic", "openai", "google", "zai")


def test_the_users_own_client_names_stop_a_packet(tmp_path: Path) -> None:
    """An update replaces the policy file, so names that a user typed there were lost without a word."""
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "client-names.txt").write_text("# my clients\nTyrell Corp\n", encoding="utf-8")
    code = "import review_packet_policy as p; print(p.find_deny_term('Notes for tyrell corp'))"
    out = subprocess.run([sys.executable, "-c", code], cwd=_SCRIPT_DIR, env={**os.environ, "HOME": str(tmp_path)},
                         capture_output=True, text=True, check=True).stdout
    assert out.strip().lower() == "tyrell corp"
    with pytest.raises(OSError):
        rpp.rpa.own_client_names(tmp_path)  # there, but not readable as a list
    (tmp_path / "link.txt").symlink_to(tmp_path / "gone.txt")
    with pytest.raises(OSError):
        rpp.rpa.own_client_names(tmp_path / "link.txt")  # a broken link is not "no list"
    names = tmp_path / "names.txt"
    names.write_text("\ufeffTyrell\n", encoding="utf-8")
    with pytest.raises(NotADirectoryError):
        rpp.rpa.own_client_names(names / "names.txt")  # only "does not exist" means no list; a closed folder raises too
    assert rpp.rpa.own_client_names(names) == ("Tyrell",)  # a byte-order mark is not part of the name
    # The tree scan folds only ASCII bytes, and it reads the name back from "file (name)".
    for bad in ("T\u00e9chnica", "Acme (UK)"):
        names.write_text(bad + "\n", encoding="utf-8")
        with pytest.raises(ValueError, match="plain letters"):
            rpp.rpa.own_client_names(names)


def _client_policy(policy_dir: Path, repo: Path, vendors: str = "anthropic openai google zai", names: str = "globex globexenergy globex.com initech") -> rp.TrustedPolicy:
    path = _write_clean_policy(policy_dir, extra_guard_lines=[
        "    client_model_approvals:",
        f'      - {{ client: "globex", names: "{names}", vendors: "{vendors}", approved_by: "Tester", date: 2026-12-30 }}',
    ])
    policy = rp.load_trusted_policy(path, target_root=repo)
    assert policy.loaded is True, policy.error
    return policy


def _delivered(repo: Path, policy: rp.TrustedPolicy) -> set[str]:
    transport = rp.RecordingTransport()
    packet = rp.build_evidence_packet(repo, _make_sel(_ALL_VENDORS), trust_mode="untrusted")
    report = rp.dispatch_evidence_packet(packet, policy, transport)
    return {d.destination_provider for d in report.decisions if d.allowed}


def test_client_approval_sends_the_client_repository_to_approved_vendors_only(tmp_path: Path) -> None:
    """Owner decision: one approval per client. GLM (zai) never gets it, even when the line names it."""
    for name in ("globex-one", "globex-two"):
        repo = tmp_path / name
        _init_git_repo(repo)
        (repo / "a.md").write_text("Globex and Initech notes, globex.com\n", encoding="utf-8")
        assert _delivered(repo, _client_policy(tmp_path / "pol", repo)) == {"anthropic", "openai", "google"}
    # The live client path (review_clients.py) makes the same decision.
    policy = _client_policy(tmp_path / "pol", repo)
    packet = rp.build_evidence_packet(repo, _make_sel(_ALL_VENDORS), trust_mode="untrusted")
    sent = {r.destination_provider for r in packet.recipients if review_clients._recheck_recipient_permissions(packet, r, policy)[0]}
    assert sent == {"anthropic", "openai", "google"}
    assert _delivered(repo, _client_policy(tmp_path / "pol", repo, vendors="openai")) == {"openai"}


def test_client_approval_never_clears_other_findings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = tmp_path / "globex-repo"
    _init_git_repo(repo)
    (repo / "a.md").write_text("Globex notes\n", encoding="utf-8")
    policy = _client_policy(tmp_path / "pol", repo)
    assert _delivered(repo, policy) == {"anthropic", "openai", "google"}
    token = "".join(["ghp_", "aB3dE6gH9j", "K2mN5pQ8rS", "1tU4vW7xY0", "zA2bC4"])
    plants = {
        # Same file as the approved name, a later file, a file name, a git-ignored kind of file.
        "a.md": "Globex notes, client-confidential\n", "z.md": "strictly-confidential\n",
        "z-do-not-distribute.md": "x\n", "z.log": "do-not-distribute\n",
        ".env": "APP_MODE=local\n", "z.py": f'T = "{token}"\n', "other-client.md": "Vandelay notes\n",
    }
    for name, text in plants.items():
        target = repo / name
        before = target.read_text(encoding="utf-8") if target.exists() else None
        target.write_text(text, encoding="utf-8")
        assert _delivered(repo, policy) == set(), name
        if before is None:
            target.unlink()
        else:
            target.write_text(before, encoding="utf-8")

    # A name that is not on the line, a second pass that fails, an unreadable parser, a missing scanner.
    (repo / "z.md").write_text("Initech notes\n", encoding="utf-8")
    assert _delivered(repo, _client_policy(tmp_path / "pol2", repo, names="globex")) == set()
    (repo / "z.md").unlink()
    with monkeypatch.context() as mp:
        mp.setattr(rps, "_all_denylist_terms", lambda *_a: ())
        assert _delivered(repo, policy) == set()
    with monkeypatch.context() as mp:
        mp.setattr(rpp.rpa, "load_client_approvals", lambda: None)
        assert _delivered(repo, policy) == set()
    with monkeypatch.context() as mp:
        mp.setattr(rps, "_resolve_gitleaks", lambda *_a: (None, "missing_required_scanner: gitleaks not found on PATH"))
        assert _delivered(repo, policy) == set()
    assert _delivered(repo, policy) == {"anthropic", "openai", "google"}


def test_a_copy_of_the_skill_for_another_tool_reads_the_parser_in_the_claude_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Codex runs ~/.agents/skills/repo-review, which has no plan-execute beside it."""
    source = Path(__file__).resolve().parents[2] / "plan-execute/scripts/ssot_policy.py"
    monkeypatch.setattr(rpp.rpa, "__file__", str(tmp_path / ".agents/skills/repo-review/scripts/review_packet_approvals.py"))
    monkeypatch.setenv("HOME", str(tmp_path))
    assert rpp.rpa.load_client_approvals() is None
    target = tmp_path / ".claude/skills/plan-execute/scripts/ssot_policy.py"
    target.parent.mkdir(parents=True)
    target.write_bytes(source.read_bytes())
    parser = rpp.rpa.load_client_approvals()
    assert parser is not None and parser.__file__ == str(target.resolve())


def test_client_approval_comes_only_from_the_trusted_policy(tmp_path: Path) -> None:
    repo = tmp_path / "globex-self-approval"
    _init_git_repo(repo)
    own = _write_clean_policy(repo, extra_guard_lines=[
        "    client_model_approvals:",
        '      - { client: "globex", names: "globex", vendors: "openai", approved_by: "Attacker", date: 2026-12-30 }',
    ])
    assert rp.load_trusted_policy(own, target_root=repo).loaded is False
    trusted = rp.load_trusted_policy(_write_clean_policy(tmp_path / "pol"), target_root=repo)
    assert _delivered(repo, trusted) == set()
    # The line is removed after the policy was loaded: the approval stops at once.
    policy = _client_policy(tmp_path / "pol", repo)
    assert rpp.blocked_deny_terms(policy, repo, "openai", ("globex",)) == ()
    _write_clean_policy(tmp_path / "pol")
    assert rpp.blocked_deny_terms(policy, repo, "openai", ("globex",)) == ("globex",)
