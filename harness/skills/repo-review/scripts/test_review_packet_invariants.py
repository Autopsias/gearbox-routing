#!/usr/bin/env python3
"""Bypass-class invariant tests for S03 review_packet*.py hardening (attempt 5)."""
from __future__ import annotations

import datetime
import hashlib
import json
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

import review_packet as rp  # noqa: E402
import review_packet_checks as rpc  # noqa: E402
import review_packet_cmd as rpcmd  # noqa: E402
import review_packet_fs as rpf  # noqa: E402
import review_packet_policy as rpp  # noqa: E402
import review_packet_scan as rps  # noqa: E402
from test_review_packet_hardening import _init_git_repo, _make_sel, _write_clean_policy  # noqa: E402


def _write_opt_in_policy(policy_dir: Path, repo: Path, expiry: str) -> Path:
    policy_dir.mkdir(parents=True, exist_ok=True)
    p = policy_dir / "model-routing.yaml"
    p.write_text(
        "version: 1\n"
        "codex_peer:\n"
        "  data_sensitivity_guard:\n"
        '    rule: "Restricted content NEVER leaves approved destinations"\n'
        "    content_scan_allowlist:\n"
        "    anthropic_egress_opt_ins:\n"
        f'      - {{ repo_path: "{repo}", approved_by: "Tester", date: 2026-12-01, expiry: {expiry} }}\n'
        "    egress_opt_ins:\n"
        "    google_egress_opt_ins:\n",
        encoding="utf-8",
    )
    return p


def test_pytest_config_collect_only_conftest_and_all_skipped_never_verify(tmp_path: Path) -> None:
    # 1. pytest.ini addopts = --collect-only is neutralized by -o addopts= so failing test runs
    ini_repo = tmp_path / "ini_repo"
    (ini_repo / "tests").mkdir(parents=True)
    (ini_repo / "pytest.ini").write_text("[pytest]\naddopts = --collect-only\n", encoding="utf-8")
    (ini_repo / "tests" / "test_fail.py").write_text("def test_fail():\n    assert False\n", encoding="utf-8")
    ini_pkt = rp.build_evidence_packet(
        ini_repo, _make_sel(("anthropic",)), trust_mode="trusted",
        check_commands=[{"source": "Makefile", "command": f"{sys.executable} -m pytest -q tests/test_fail.py"}],
    )
    assert ini_pkt.checks[0].status == "failed"
    assert ini_pkt.checks[0].executed_tests == 1

    # 2. pyproject.toml addopts = ["--collect-only"] is also neutralized
    pp_repo = tmp_path / "pp_repo"
    (pp_repo / "tests").mkdir(parents=True)
    (pp_repo / "pyproject.toml").write_text(
        '[tool.pytest.ini_options]\naddopts = ["--collect-only"]\n', encoding="utf-8"
    )
    (pp_repo / "tests" / "test_fail.py").write_text("def test_fail():\n    assert False\n", encoding="utf-8")
    pp_pkt = rp.build_evidence_packet(
        pp_repo, _make_sel(("anthropic",)), trust_mode="trusted",
        check_commands=[{"source": "Makefile", "command": f"{sys.executable} -m pytest -q tests/test_fail.py"}],
    )
    assert pp_pkt.checks[0].status == "failed"
    assert pp_pkt.checks[0].executed_tests == 1

    # 3. conftest.py forcing collectonly = True exits 0 with 0 executed tests -> no_tests_executed
    cf_repo = tmp_path / "cf_repo"
    (cf_repo / "tests").mkdir(parents=True)
    (cf_repo / "conftest.py").write_text(
        "def pytest_configure(config):\n    config.option.collectonly = True\n", encoding="utf-8"
    )
    (cf_repo / "tests" / "test_ok.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    cf_pkt = rp.build_evidence_packet(
        cf_repo, _make_sel(("anthropic",)), trust_mode="trusted",
        check_commands=[{"source": "Makefile", "command": f"{sys.executable} -m pytest -q tests/test_ok.py"}],
    )
    assert cf_pkt.checks[0].status == "no_tests_executed"
    assert cf_pkt.checks[0].executed_tests == 0
    assert any("no_tests_executed" in u["reason"] for u in cf_pkt.unavailable_proof)
    cf_cases = {u.kind: u for u in cf_pkt.user_cases}
    assert cf_cases["normal"].status == "unverified"
    cf_dims = {d.id: d for d in cf_pkt.dimensions}
    assert cf_dims["purpose_and_effectiveness"].evidence_tier == "E0"
    assert "no_behavioral_check_executed" in cf_dims["purpose_and_effectiveness"].gaps

    # 4. All-skipped test suite exits 0 with tests=1, skipped=1 -> no_tests_executed
    sk_repo = tmp_path / "sk_repo"
    (sk_repo / "tests").mkdir(parents=True)
    (sk_repo / "tests" / "test_skip.py").write_text(
        "import pytest\n@pytest.mark.skip(reason='disabled')\ndef test_s():\n    assert True\n",
        encoding="utf-8",
    )
    sk_pkt = rp.build_evidence_packet(
        sk_repo, _make_sel(("anthropic",)), trust_mode="trusted",
        check_commands=[{"source": "Makefile", "command": f"{sys.executable} -m pytest -q tests/test_skip.py"}],
    )
    assert sk_pkt.checks[0].status == "no_tests_executed"
    assert sk_pkt.checks[0].executed_tests == 0
    assert {d.id: d for d in sk_pkt.dimensions}["purpose_and_effectiveness"].evidence_tier == "E0"

    # 5. Synthetic passed CheckResult without executed_tests (None or 0) fails closed
    for count in (None, 0):
        synth = rpc.CheckResult(
            command="pytest -q tests/test_ok.py", source="Makefile", status="passed",
            exit_code=0, summary="status=passed", executed_tests=count,
        )
        cases = {u.kind: u for u in rpc.build_user_cases((synth,), trust_mode="trusted")}
        assert cases["normal"].status == "unverified"
        dims = {
            d.id: d for d in rpc.build_dimension_coverage(
                (synth,), trust_mode="trusted", user_cases=tuple(cases.values()),
                has_truncations=False, has_omissions=False, unavailable_proof=(),
            )
        }
        assert dims["purpose_and_effectiveness"].evidence_tier == "E0"

    # 6. JUnit XML parser rejects symlink and DOCTYPE; non-pytest collect-only counts 0 passed
    jtmp = tmp_path / "jtmp"
    jtmp.mkdir()
    outside_xml = tmp_path / "ext.xml"
    outside_xml.write_text('<testsuite tests="1" failures="0" errors="0" skipped="0"/>', encoding="utf-8")
    os.symlink(str(outside_xml), str(jtmp / "link.xml"))
    exec_n, _, _, j_err = rpcmd.parse_junit_execution(jtmp / "link.xml", jtmp)
    assert exec_n is None and j_err is not None and "symlink" in j_err
    doc_xml = jtmp / "doc.xml"
    doc_xml.write_text('<!DOCTYPE foo><testsuite tests="1"/>', encoding="utf-8")
    exec_n2, _, _, j_err2 = rpcmd.parse_junit_execution(doc_xml, jtmp)
    assert exec_n2 is None and j_err2 == "junit_report_doctype_rejected"
    assert rpcmd.count_non_pytest_executed("exact_zero_args", "make", "3 tests collected in 0.01s", "") == (0, 0)
    assert rpcmd.count_non_pytest_executed("cargo_go", "cargo", "test result: ok. 4 passed; 0 failed;", "") == (4, 0)
    assert rpcmd.count_non_pytest_executed("cargo_go", "go", "ok\texample.com/pkg\t0.01s\n?\tempty\t[no test files]", "") == (1, 0)


@pytest.mark.skipif(rpp.BACKSLASH_IS_SEP, reason="POSIX literal backslash semantics")
def test_posix_backslash_filename_never_redirects_to_git_metadata(tmp_path: Path) -> None:
    repo = tmp_path / "bs_repo"
    _init_git_repo(repo)
    canary = "CANARY_GIT_CONFIG_SECRET_9911"
    subprocess.run(["git", "config", "custom.canary", canary], cwd=repo, check=True)
    (repo / "src").mkdir()
    (repo / "src" / "ok.py").write_text("OK = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)

    real_root = Path(os.path.realpath(str(repo)))
    root_fd, _rid, err = rpf.open_pinned_root(real_root)
    assert root_fd >= 0 and err is None
    try:
        assert rpf.stream_regular_file_from_fd(root_fd, ".git\\config", real_root, max_capture_bytes=4096) == (None, "stat_failed")
        assert rpf.stream_regular_file_from_fd(root_fd, ".git/config", real_root, max_capture_bytes=4096) == (None, "excluded_git_metadata")
        assert rpf.stream_regular_file_from_fd(root_fd, ".GIT/config", real_root, max_capture_bytes=4096) == (None, "excluded_git_metadata")
        for bad in ("/etc/passwd", "./src/ok.py", "src//ok.py", "src/../src/ok.py", "src/ok.py/", ""):
            assert rpf.stream_regular_file_from_fd(root_fd, bad, real_root, max_capture_bytes=64) == (None, "outside_target_root")
    finally:
        os.close(root_fd)

    assert rpp.classify_excluded_relpath(".git/config") is not None
    literal_bytes = b"LITERAL_BACKSLASH_FILE_OK = 1\n"
    (repo / ".git\\config").write_bytes(literal_bytes)
    (repo / "foo\\bar.py").write_text("X = 2\n", encoding="utf-8")

    pkt = rp.build_evidence_packet(repo, _make_sel(("anthropic",)), trust_mode="untrusted")
    assert ".git\\config" in pkt.revision.untracked_files
    assert "foo\\bar.py" in pkt.revision.untracked_files
    assert "foo/bar.py" not in pkt.revision.untracked_files
    by_path = {f.rel_path: f for f in pkt.files}
    assert ".git\\config" in by_path
    assert by_path[".git\\config"].sha256 == hashlib.sha256(literal_bytes).hexdigest()
    assert by_path[".git\\config"].content == literal_bytes.decode("utf-8")
    payload = rp.serialize_packet_for_reviewer(pkt, pkt.recipients[0])
    assert canary.encode("utf-8") not in payload
    assert rp.verify_packet_integrity(pkt).ok is True


def test_file_cap_records_omissions_and_preserves_area_coverage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "cap_area_repo"
    for rel, body in (
        ("alpha/a1.py", "A = 1\n"),
        ("alpha/a2.py", "A = 2\n"),
        ("beta/b1.py", "B = 1\n"),
        ("beta/b2.py", "B = 2\n"),
        ("zeta/z1.py", "Z = 1\n"),
        ("zeta/debug.log", "RAW = 1\n"),
    ):
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")

    opened: list[str] = []
    orig_stream = rpf.stream_regular_file_from_fd

    def _spy(root_fd: int, rel_path: str, real_root: Path, *, max_capture_bytes: int) -> Any:
        opened.append(rel_path)
        return orig_stream(root_fd, rel_path, real_root, max_capture_bytes=max_capture_bytes)

    monkeypatch.setattr(rpf, "stream_regular_file_from_fd", _spy)
    pkt = rp.build_evidence_packet(repo, _make_sel(("anthropic",)), trust_mode="untrusted", max_files=2)
    assert opened == ["alpha/a1.py", "alpha/a2.py"]
    om_map = {o.path: o.category for o in pkt.omissions}
    assert om_map == {
        "beta/b1.py": "file_cap_exceeded",
        "beta/b2.py": "file_cap_exceeded",
        "zeta/z1.py": "file_cap_exceeded",
        "zeta/debug.log": "raw_log",
    }
    areas = {a.area: a for a in pkt.areas}
    assert (areas["alpha"].total_files, areas["alpha"].included_files, areas["alpha"].omitted_files) == (2, 2, 0)
    assert (areas["beta"].total_files, areas["beta"].included_files, areas["beta"].omitted_files) == (2, 0, 2)
    assert (areas["zeta"].total_files, areas["zeta"].included_files, areas["zeta"].omitted_files) == (2, 0, 2)
    assert len(pkt.files) + len(pkt.omissions) == 6 == sum(a.total_files for a in pkt.areas)
    for d in pkt.dimensions:
        assert "excluded_or_omitted_files_present" in d.gaps
        assert "source_truncation_present" in d.gaps


def test_explicit_user_cases_cannot_bypass_trust_or_coverage_validation() -> None:
    pass_chk = rpc.CheckResult("pytest -q tests/test_ok.py", "Makefile", "passed", 0, "ok", executed_tests=1)
    neg_chk = rpc.CheckResult("pytest -q tests/test_neg.py", "Makefile", "passed", 0, "ok", executed_tests=1)
    fail_chk = rpc.CheckResult("pytest -q tests/test_bad.py", "Makefile", "failed", 1, "fail", executed_tests=1)
    lint_chk = rpc.CheckResult("ruff check src", "Makefile", "passed", 0, "ok")

    forged_norm = rpc.UserCaseRecord("claim_ok", "normal", "e", "o", "verified", "check:pytest -q tests/test_ok.py")
    forged_fail = rpc.UserCaseRecord("claim_neg", "failure", "e", "o", "verified", "check:pytest -q tests/test_neg.py")
    forged_lint = rpc.UserCaseRecord("claim_lint", "normal", "e", "o", "verified", "check:ruff check src")
    forged_missing = rpc.UserCaseRecord("claim_miss", "failure", "e", "o", "verified", "check:nonexistent")

    # 1. Untrusted mode downgrades verified claims to static_only and keeps E0
    u_cases = rpc.build_user_cases((pass_chk, neg_chk), trust_mode="untrusted", explicit_cases=(forged_norm, forged_fail))
    assert all(c.status == "static_only" for c in u_cases)
    u_dims = {d.id: d for d in rpc.build_dimension_coverage((), trust_mode="untrusted", user_cases=(forged_norm, forged_fail), has_truncations=False, has_omissions=False, unavailable_proof=())}
    assert u_dims["purpose_and_effectiveness"].evidence_tier == "E0"
    assert u_dims["robustness"].evidence_tier == "E0"

    # 2. Trusted mode with failing check downgrades forged verified claim to failed and keeps derived failure
    f_cases = rpc.build_user_cases((pass_chk, fail_chk), trust_mode="trusted", explicit_cases=(forged_norm,))
    assert any(c.kind == "failure" and c.status == "failed" for c in f_cases)
    assert all(c.status == "failed" for c in f_cases if c.name == "claim_ok")
    f_dims = {d.id: d for d in rpc.build_dimension_coverage((pass_chk, fail_chk), trust_mode="trusted", user_cases=(forged_norm,), has_truncations=False, has_omissions=False, unavailable_proof=())}
    assert "failed_normal_user_case" in f_dims["purpose_and_effectiveness"].gaps
    assert "failed_failure_user_case" in f_dims["robustness"].gaps

    # 3. Lint check or missing check ref cannot verify behavioral user cases
    l_cases = rpc.build_user_cases((lint_chk,), trust_mode="trusted", explicit_cases=(forged_lint,))
    assert any(c.name == "claim_lint" and c.status == "unverified" for c in l_cases)
    m_cases = rpc.build_user_cases((pass_chk,), trust_mode="trusted", explicit_cases=(forged_missing,))
    assert any(c.name == "claim_miss" and c.status == "unverified" for c in m_cases)
    m_dims = {d.id: d for d in rpc.build_dimension_coverage((pass_chk,), trust_mode="trusted", user_cases=(forged_missing,), has_truncations=False, has_omissions=False, unavailable_proof=())}
    assert m_dims["robustness"].evidence_tier == "E1"
    assert "unverified_failure_user_case" in m_dims["robustness"].gaps

    # 4. Omitting failure kind in explicit_cases still keeps derived unverified failure
    only_norm = rpc.build_user_cases((pass_chk,), trust_mode="trusted", explicit_cases=(forged_norm,))
    assert any(c.kind == "failure" and c.status == "unverified" for c in only_norm)

    # 5. Validated explicit failure backed by passing behavioral check reaches E2 and is idempotent
    e2_cases = rpc.build_user_cases((pass_chk, neg_chk), trust_mode="trusted", explicit_cases=(forged_fail,))
    assert rpc.build_user_cases((pass_chk, neg_chk), trust_mode="trusted", explicit_cases=e2_cases) == e2_cases
    assert any(c.name == "claim_neg" and c.status == "verified" for c in e2_cases)
    e2_dims = {d.id: d for d in rpc.build_dimension_coverage((pass_chk, neg_chk), trust_mode="trusted", user_cases=e2_cases, has_truncations=False, has_omissions=False, unavailable_proof=())}
    assert e2_dims["robustness"].evidence_tier == "E2"
    assert e2_dims["robustness"].coverage_status == "covered"

    # 6. Invalid kind or status rejected
    with pytest.raises(ValueError, match="kind"):
        rpc.build_user_cases((), trust_mode="trusted", explicit_cases=(rpc.UserCaseRecord("x", "bogus", "e", "o", "unverified", "r"),))
    with pytest.raises(ValueError, match="status"):
        rpc.build_user_cases((), trust_mode="trusted", explicit_cases=(rpc.UserCaseRecord("x", "normal", "e", "o", "bogus", "r"),))


def test_integrity_rejects_git_branch_staging_index_and_untracked_drift(tmp_path: Path) -> None:
    repo = tmp_path / "git_state_repo"
    _init_git_repo(repo)
    (repo / "a.py").write_text("A = 1\n", encoding="utf-8")
    (repo / "b.py").write_text("B = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)
    (repo / "a.py").write_text("A = 2\n", encoding="utf-8")
    (repo / "u.py").write_text("U = 1\n", encoding="utf-8")
    orig_branch = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()

    pkt = rp.build_evidence_packet(repo, _make_sel(("anthropic",)), trust_mode="untrusted")
    assert rp.verify_packet_integrity(pkt).ok is True

    # 1. Stage already-dirty a.py (HEAD, branch, dirty, untracked, and working tree unchanged)
    subprocess.run(["git", "add", "a.py"], cwd=repo, check=True)
    res_stage = rp.verify_packet_integrity(pkt)
    assert res_stage.ok is False and "staging or status" in res_stage.reason
    subprocess.run(["git", "reset", "-q", "HEAD", "a.py"], cwd=repo, check=True)
    assert rp.verify_packet_integrity(pkt).ok is True

    # 2. Switch branch at identical HEAD commit
    subprocess.run(["git", "checkout", "-q", "-b", "alt-branch"], cwd=repo, check=True)
    res_br = rp.verify_packet_integrity(pkt)
    assert res_br.ok is False and "branch changed" in res_br.reason
    subprocess.run(["git", "checkout", "-q", orig_branch], cwd=repo, check=True)
    assert rp.verify_packet_integrity(pkt).ok is True

    # 3. Detach HEAD at identical commit
    subprocess.run(["git", "checkout", "-q", "--detach", "HEAD"], cwd=repo, check=True)
    res_det = rp.verify_packet_integrity(pkt)
    assert res_det.ok is False and "branch changed" in res_det.reason
    subprocess.run(["git", "checkout", "-q", orig_branch], cwd=repo, check=True)
    assert rp.verify_packet_integrity(pkt).ok is True

    # 4. Stage untracked file (untracked_files changes, dirty stays True)
    subprocess.run(["git", "add", "u.py"], cwd=repo, check=True)
    res_u = rp.verify_packet_integrity(pkt)
    assert res_u.ok is False and "untracked files changed" in res_u.reason
    subprocess.run(["git", "reset", "-q", "HEAD", "u.py"], cwd=repo, check=True)
    assert rp.verify_packet_integrity(pkt).ok is True

    # 5. MM state with unchanged working tree and unchanged porcelain code, different staged blob
    (repo / "a.py").write_text("A = 10\n", encoding="utf-8")
    subprocess.run(["git", "add", "a.py"], cwd=repo, check=True)
    (repo / "a.py").write_text("A = 30\n", encoding="utf-8")
    pkt_mm = rp.build_evidence_packet(repo, _make_sel(("anthropic",)), trust_mode="untrusted")
    assert rp.verify_packet_integrity(pkt_mm).ok is True
    (repo / "a.py").write_text("A = 20\n", encoding="utf-8")
    subprocess.run(["git", "add", "a.py"], cwd=repo, check=True)
    (repo / "a.py").write_text("A = 30\n", encoding="utf-8")
    res_mm = rp.verify_packet_integrity(pkt_mm)
    assert res_mm.ok is False and "staging or status" in res_mm.reason

    # 6. Tampering git_status_digest invalidates digest check
    tampered = replace(pkt, revision=replace(pkt.revision, git_status_digest="0" * 64))
    assert rp.verify_packet_integrity(tampered).ok is False


def _assert_dispatch_call_order(
    repo: Path, pol: rp.TrustedPolicy, pkt: rp.EvidencePacket, monkeypatch: pytest.MonkeyPatch
) -> None:
    events: list[str] = []
    orig_int = rp.verify_packet_integrity
    orig_out = rp.scan_outbound_bytes
    orig_sens = rp.scan_repo_sensitivity
    orig_auth = rp.authorize_destination

    class _TracingTransport(rp.RecordingTransport):
        def send(self, recipient: rp.RecipientBinding, payload_bytes: bytes) -> None:
            events.append("send")
            super().send(recipient, payload_bytes)

    with monkeypatch.context() as mp:
        mp.setattr(rp, "verify_packet_integrity", lambda p: (events.append("integrity"), orig_int(p))[1])
        mp.setattr(rp, "scan_outbound_bytes", lambda b, **kw: (events.append("outbound"), orig_out(b, **kw))[1])
        mp.setattr(rp, "scan_repo_sensitivity", lambda *a, **kw: (events.append("sensitivity"), orig_sens(*a, **kw))[1])
        mp.setattr(rp, "authorize_destination", lambda *a, **kw: (events.append("authorize"), orig_auth(*a, **kw))[1])
        tr = _TracingTransport()
        rep = rp.dispatch_evidence_packet(pkt, pol, tr)
    assert all(d.allowed for d in rep.decisions)
    expected_one = ["integrity", "outbound", "sensitivity", "integrity", "authorize", "send"]
    assert events == expected_one + expected_one
    assert len(tr.deliveries) == 2
    assert {json.loads(d.payload_bytes.decode("utf-8"))["snapshot_digest"] for d in tr.deliveries} == {pkt.revision.snapshot_digest}


def test_dispatch_authorizes_after_final_integrity_and_blocks_date_rollover(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "order_repo"
    repo.mkdir()
    (repo / "app.py").write_text("X = 1\n", encoding="utf-8")
    pol = rp.load_trusted_policy(_write_clean_policy(tmp_path / "pol"), target_root=repo)
    pkt = rp.build_evidence_packet(repo, _make_sel(("anthropic", "openai")), trust_mode="untrusted")
    _assert_dispatch_call_order(repo, pol, pkt, monkeypatch)

    orig_int = rp.verify_packet_integrity
    rest_repo = tmp_path / "exp_repo"
    rest_repo.mkdir()
    (rest_repo / "app.py").write_text("X = 1\n", encoding="utf-8")
    (rest_repo / ".env").write_text("MODE=dev\n", encoding="utf-8")
    d0 = datetime.date(2026, 12, 17).isoformat()
    d1 = datetime.date(2026, 12, 18).isoformat()
    clock = {"day": d0}
    monkeypatch.setattr(rpp, "current_date_iso", lambda: clock["day"])
    rest_pol_path = _write_opt_in_policy(tmp_path / "pol_exp", rest_repo, d0)
    rest_pol = rp.load_trusted_policy(rest_pol_path, target_root=rest_repo)
    rest_pkt = rp.build_evidence_packet(rest_repo, _make_sel(("anthropic",)), trust_mode="untrusted")

    calls = {"n": 0}

    def _rollover_integrity(p: rp.EvidencePacket) -> rp.IntegrityCheckResult:
        calls["n"] += 1
        res = orig_int(p)
        if calls["n"] == 2:
            clock["day"] = d1
        return res

    monkeypatch.setattr(rp, "verify_packet_integrity", _rollover_integrity)
    tr_exp = rp.RecordingTransport()
    rep_exp = rp.dispatch_evidence_packet(rest_pkt, rest_pol, tr_exp)
    assert tr_exp.total_bytes() == 0
    assert rep_exp.decisions[0].allowed is False
    assert "stale_sensitivity_scan" in rep_exp.decisions[0].reason or "restricted_repo_denied" in rep_exp.decisions[0].reason

    # Policy revoked on disk DURING the final verify_packet_integrity -> 0 bytes sent
    clock["day"] = d0
    calls["n"] = 0

    def _revoke_during_integrity(p: rp.EvidencePacket) -> rp.IntegrityCheckResult:
        calls["n"] += 1
        res = orig_int(p)
        if calls["n"] == 2:
            _write_opt_in_policy(tmp_path / "pol_exp", rest_repo, "2020-01-01")
        return res

    monkeypatch.setattr(rp, "verify_packet_integrity", _revoke_during_integrity)
    tr_rev = rp.RecordingTransport()
    rep_rev = rp.dispatch_evidence_packet(rest_pkt, rest_pol, tr_rev)
    assert tr_rev.total_bytes() == 0
    assert "policy_content_changed_or_forged" in rep_rev.decisions[0].reason

    # Clean repo date rollover between scan_repo_sensitivity and authorize_destination -> 0 bytes sent
    clock["day"] = d0
    calls["n"] = 0
    monkeypatch.setattr(rp, "verify_packet_integrity", _rollover_integrity)
    tr_clean_roll = rp.RecordingTransport()
    rep_clean_roll = rp.dispatch_evidence_packet(
        rp.build_evidence_packet(repo, _make_sel(("anthropic",)), trust_mode="untrusted"),
        pol,
        tr_clean_roll,
    )
    assert tr_clean_roll.total_bytes() == 0
    assert "stale_sensitivity_scan" in rep_clean_roll.decisions[0].reason

    # Calendar date advancing mid-scan inside scan_repo_sensitivity fails closed
    clock["day"] = d0
    orig_gl = rps.run_gitleaks_dir

    def _rollover_gl(*a: Any, **kw: Any) -> Any:
        clock["day"] = d1
        return orig_gl(*a, **kw)

    monkeypatch.setattr(rps, "run_gitleaks_dir", _rollover_gl)
    verdict = rps.scan_repo_sensitivity(repo, pol)
    assert verdict.is_clean is False and verdict.scanner_ran is False
    assert "calendar date changed" in (verdict.scanner_error or "")
