"""Matrix tests for fail-closed disjoint-path PR/Local review carry (`land_pr_carry.py`)."""
from __future__ import annotations

import ast
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

import pytest

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

import land_gate as lgt  # noqa: E402
import land_pr_carry as lpc  # noqa: E402
import review_context as rvs  # noqa: E402
from worktree import git  # noqa: E402

SLUG = "plan-pr-carry"
ENV_ALLOW = [rvs.BASE_ENV, rvs.EXCLUDE_ENV, rvs.HARNESS_ENV, rvs.PLAN_DIR_ENV]


def _g(root: Path, *args: str) -> str:
    return git(list(args), root, check=True)[1]

def _commit(root: Path, rel: str, content: str | bytes, msg: str = "c") -> str:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(content) if isinstance(content, bytes) else p.write_text(content)
    _g(root, "add", "-f", "--", rel)
    _g(root, "commit", "-q", "-m", msg)
    return _g(root, "rev-parse", "HEAD")

def _sample_gates() -> list[tuple[str, dict]]:
    return [
        ("adversarial-review", {"kind": "skill", "skill": "adversarial-review", "args": "review"}),
        ("ci-check", {"kind": "argv", "argv": ["make", "check"], "cwd": ".", "env_allowlist": ENV_ALLOW}),
        ("code-review-gate", {"kind": "argv", "argv": ["bash", "scripts/session-quality-gate.sh"],
                              "cwd": ".", "env_allowlist": [rvs.BASE_ENV]}),
        ("cross-family-review-high", {"kind": "argv", "argv": ["python3", "skills/plan-execute/scripts/llm_review_gate.py",
                                                               "--level", "high", "--reviewer", "codex"],
                                      "cwd": ".", "env_allowlist": ENV_ALLOW}),
        ("eval-smoke-baseline", {"kind": "skill", "skill": "eval", "args": "--smoke"}),
        ("full-suite-gate", {"kind": "argv", "argv": ["bash", "scripts/session-quality-gate.sh", "--land-extras"],
                             "cwd": ".", "env_allowlist": ENV_ALLOW}),
        ("land-tests", {"kind": "argv", "argv": ["pytest", "-q"], "cwd": ".", "env_allowlist": ENV_ALLOW}),
        ("llm-review-high", {"kind": "argv", "argv": ["/bin/sh", "-c", "python3 skills/plan-execute/scripts/llm_review_gate.py --level high"],
                             "cwd": ".", "env_allowlist": ENV_ALLOW}),
        ("plan-execute-port-coverage", {"kind": "argv", "argv": ["pytest", "-q"], "cwd": ".", "env_allowlist": ENV_ALLOW}),
        ("review-adversarial-general", {"kind": "skill", "skill": "review-adversarial-general", "args": ""}),
        ("test-orchestrate", {"kind": "skill", "skill": "test-orchestrate", "args": "--run-first"}),
    ]


class PRRepo:
    """Real git repo + linked plan worktree matching production two-lane isolation."""

    def __init__(self, tmp: Path, *, ssot: Path):
        self.root = tmp / "repo"
        self.plan_tree = tmp / "plan-wt"
        self.root.mkdir()
        self.ssot = ssot
        _g(self.root, "init", "-q", "-b", "main")
        _g(self.root, "config", "user.email", "t@t")
        _g(self.root, "config", "user.name", "t")
        (self.root / ".claude").mkdir()
        (self.root / ".claude" / "eval-gates.json").write_text("{}\n")
        (self.root / "src").mkdir()
        (self.root / "src" / "keep.py").write_text("L1 = 1\nL2 = 2\nL3 = 3\nL4 = 4\nL5 = 5\n")
        (self.root / "src" / "base.py").write_text("B = 1\n")
        _g(self.root, "add", ".claude/eval-gates.json", "src/keep.py", "src/base.py")
        _g(self.root, "commit", "-q", "-m", "init")
        _g(self.root, "worktree", "add", "-q", "-b", f"plan/{SLUG}", str(self.plan_tree), "main")
        _commit(self.plan_tree, "src/plan_work.py", "def work():\n    return 1\n", "plan work")
        self.plan_dir = self.root / "_plans" / SLUG
        self.plan_dir.mkdir(parents=True)
        (self.plan_dir / "manifest.json").write_text(json.dumps({"plan_schema_version": 6, "sessions": [{"id": "s01"}]}))
        self.ctx = {"root": str(self.root), "slug": SLUG, "plan_tree": str(self.plan_tree), "branch": f"plan/{SLUG}"}
        self.gates = _sample_gates()

    def main_commit(self, rel: str, content: str | bytes, msg: str = "main move") -> str:
        return _commit(self.root, rel, content, msg)
    def plan_commit(self, rel: str, content: str | bytes, msg: str = "plan edit") -> str:
        return _commit(self.plan_tree, rel, content, msg)
    def sync_and_record(self, *, record_note: str = "r1") -> tuple[str, str, str]:
        base = _g(self.root, "rev-parse", "main")
        _g(self.plan_tree, "merge", "-q", "--no-edit", base)
        reviewed = self.plan_commit(f"_plans/{SLUG}/record.txt", f"{record_note}\n", "record")
        key = f"{base}:tree-{reviewed[:8]}:{lgt._gate_set_digest(self.gates)}"
        return base, reviewed, key
    def seed_passed(self, gates: list[tuple[str, dict]] | None = None) -> tuple[dict, str, str, str]:
        glist = gates or self.gates
        base, reviewed, key = self.sync_and_record(record_note="r1")
        st = {"base_sha": base, "reviewed_sha": reviewed, "gate_key": key}
        st["carry_basis"] = json.loads(json.dumps(
            lpc.basis(self.plan_dir, self.ctx, st, glist, base, self.plan_tree, key)))
        st["argv_gates"] = {
            "llm-review-high": {"gate_id": "llm-review-high", "outcome": "pass", "findings_count": 0, "gate_key": key},
            "code-review-gate": {"gate_id": "code-review-gate", "outcome": "pass", "findings_count": 0, "gate_key": key},
            "ci-check": {"gate_id": "ci-check", "outcome": "pass", "findings_count": 0, "gate_key": key},
            "full-suite-gate": {"gate_id": "full-suite-gate", "outcome": "pass", "findings_count": 0, "gate_key": key},
            "land-tests": {"gate_id": "land-tests", "outcome": "pass", "findings_count": 0, "gate_key": key},
            "plan-execute-port-coverage": {"gate_id": "plan-execute-port-coverage", "outcome": "pass", "findings_count": 0, "gate_key": key},
        }
        st["skill_gates"] = {
            "adversarial-review": {"gate_id": "adversarial-review", "outcome": "pass", "findings_count": 0, "gate_key": key},
            "review-adversarial-general": {"gate_id": "review-adversarial-general", "outcome": "pass", "findings_count": 0, "gate_key": key},
            "test-orchestrate": {"gate_id": "test-orchestrate", "outcome": "pass", "findings_count": 0, "gate_key": key},
            "eval-smoke-baseline": {"gate_id": "eval-smoke-baseline", "outcome": "pass", "findings_count": 0, "gate_key": key},
        }
        st["on_box_gates"] = {
            "cross-family-review-high": {"gate_id": "cross-family-review-high", "outcome": lpc.VERIFIED_ON_BOX, "gate_key": key},
        }
        return st, base, reviewed, key


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> PRRepo:
    ssot = tmp_path / "model-routing.yaml"
    ssot.write_text("version: 47\nverification:\n  claude_verifier_under_codex_harness: false\n")
    monkeypatch.setenv("PLAN_EXECUTE_ROUTING_SSOT", str(ssot))
    monkeypatch.delenv(lpc.MODE_ENV, raising=False)
    return PRRepo(tmp_path, ssot=ssot)

def test_mode_defaults_and_fail_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(lpc.MODE_ENV, raising=False)
    assert lpc.mode() == "on"
    for raw, expected in [("on", "on"), ("ON", "on"), ("1", "on"), ("shadow", "shadow"),
                          ("off", "off"), ("0", "off"), ("", "off"), ("true", "off"), ("bogus", "off")]:
        monkeypatch.setenv(lpc.MODE_ENV, raw)
        assert lpc.mode() == expected

def test_basis_schema_and_targeted_excludes(repo: PRRepo) -> None:
    repo.main_commit(".review-exclude", "# comment\nfixtures/ignored\n\n")
    base0 = _g(repo.root, "rev-parse", "main")
    _g(repo.plan_tree, "merge", "-q", "--no-edit", base0)
    repo.plan_commit("fixtures/ignored/a.txt", "ignored\n", "add ignored")
    repo.plan_commit("_plans/other-plan/note.md", "other\n", "other plan file")
    repo.plan_commit(".review-exclude", "fixtures/ignored\nsrc/plan_work.py\n", "plan attempts self-exclude")
    base, reviewed, key = repo.sync_and_record(record_note="r1")
    st = {"base_sha": base, "reviewed_sha": reviewed}
    b = lpc.basis(repo.plan_dir, repo.ctx, st, repo.gates, base, repo.plan_tree, key)
    expected_keys = {
        "carry_version", "base_sha", "reviewed_sha", "gate_key", "plan_tree_id", "plan_paths",
        "plan_blobs_head", "plan_blobs_base", "patch_id", "gate_set_digest", "excludes",
        "land_harness", "claude_verifier_allowed", "routing_ssot_digest", "outer_registry_digest",
    }
    assert set(b) == expected_keys
    assert b["excludes"] == [f"_plans/{SLUG}", "fixtures/ignored"]
    assert "src/plan_work.py" in b["plan_paths"]
    assert "_plans/other-plan/note.md" in b["plan_paths"]
    assert "fixtures/ignored/a.txt" not in b["plan_paths"]
    assert all(not p.startswith(f"_plans/{SLUG}/") for p in b["plan_paths"])


def test_positive_disjoint_carry_and_consecutive_moves(repo: PRRepo) -> None:
    st, _, _, key1 = repo.seed_passed()
    st["on_box_hold"] = ["cross-family-review-high"]
    st["on_box_hold_causes"] = {"cross-family-review-high": "cross_family"}
    repo.main_commit("skills/unrelated/helper.py", "X = 1\n", "unrelated skill")
    repo.main_commit("_plans/sibling-plan/PLAN.html", "<html/>\n", "sibling plan")
    base2, rev2, key2 = repo.sync_and_record(record_note="r2")
    st.update(base_sha=base2, reviewed_sha=rev2)
    res = lpc.prepare_gates(repo.plan_dir, repo.ctx, st, repo.gates, base2, {"land_path": str(repo.plan_tree)}, key2)
    assert res["decision"] == "carry" and res["reason"] is None
    assert res["carried"] == ["adversarial-review", "cross-family-review-high", "llm-review-high", "review-adversarial-general"]
    blocking_test_gates = {"ci-check", "code-review-gate", "eval-smoke-baseline", "full-suite-gate",
                           "land-tests", "plan-execute-port-coverage", "test-orchestrate"}
    assert set(res["rerun"]) == blocking_test_gates
    assert st["argv_gates"]["llm-review-high"]["gate_key"] == key2
    assert st["argv_gates"]["llm-review-high"]["carried_from"] == key1
    assert st["argv_gates"]["llm-review-high"]["carried_n"] == 1
    assert st["skill_gates"]["review-adversarial-general"]["gate_key"] == key2
    for tg in blocking_test_gates:
        assert tg not in st["argv_gates"] and tg not in st["skill_gates"]
    assert st["on_box_gates"]["cross-family-review-high"]["gate_key"] == key2
    assert st["on_box_hold"] == ["cross-family-review-high"]
    assert st["on_box_hold_causes"] == {"cross-family-review-high": "cross_family"}
    repo.main_commit("docs/readme.md", "hi\n", "docs move")
    base3, rev3, key3 = repo.sync_and_record(record_note="r3")
    st.update(base_sha=base3, reviewed_sha=rev3)
    res2 = lpc.prepare_gates(repo.plan_dir, repo.ctx, st, repo.gates, base3, {"land_path": str(repo.plan_tree)}, key3)
    assert res2["decision"] == "carry"
    assert st["argv_gates"]["llm-review-high"]["carried_n"] == 2
    events = [json.loads(ln) for ln in (repo.plan_dir / "run.ndjson").read_text().splitlines() if ln.strip()]
    carry_evs = [e for e in events if e.get("event") == "land_pr_carry"]
    assert len(carry_evs) == 2 and carry_evs[0]["decision"] == "carry" and carry_evs[1]["carried"] == res2["carried"]


def test_same_key_resume_is_noop_and_preserves_records(repo: PRRepo) -> None:
    st, base, _, key = repo.seed_passed()
    res = lpc.prepare_gates(repo.plan_dir, repo.ctx, st, repo.gates, base, {"land_path": str(repo.plan_tree)}, key)
    assert res["decision"] == "noop" and res["reason"] == "same-key"
    assert st["argv_gates"]["code-review-gate"]["gate_key"] == key
    assert st["skill_gates"]["test-orchestrate"]["gate_key"] == key


def test_local_lane_detached_worktree_teardown_still_carries(repo: PRRepo, tmp_path: Path) -> None:
    wt1 = tmp_path / "local-wt-1"
    base1 = _g(repo.root, "rev-parse", "main")
    _g(repo.root, "worktree", "add", "--detach", str(wt1), base1)
    _g(wt1, "merge", "--no-ff", "-m", "m1", f"plan/{SLUG}")
    rev1 = _g(wt1, "rev-parse", "HEAD")
    key1 = f"{base1}:local1"
    st = {"base_sha": base1, "reviewed_sha": rev1, "gate_key": key1}
    st["carry_basis"] = json.loads(json.dumps(lpc.basis(repo.plan_dir, repo.ctx, st, repo.gates, base1, wt1, key1)))
    st["argv_gates"] = {"llm-review-high": {"outcome": "pass", "findings_count": 0, "gate_key": key1}}
    _g(repo.root, "worktree", "remove", "--force", str(wt1))
    repo.main_commit("src/other.py", "O = 2\n", "unrelated main")
    base2 = _g(repo.root, "rev-parse", "main")
    wt2 = tmp_path / "local-wt-2"
    _g(repo.root, "worktree", "add", "--detach", str(wt2), base2)
    _g(wt2, "merge", "--no-ff", "-m", "m2", f"plan/{SLUG}")
    rev2 = _g(wt2, "rev-parse", "HEAD")
    key2 = f"{base2}:local2"
    st.update(base_sha=base2, reviewed_sha=rev2)
    res = lpc.prepare_gates(repo.plan_dir, repo.ctx, st, repo.gates, base2, {"land_path": str(wt2)}, key2)
    _g(repo.root, "worktree", "remove", "--force", str(wt2))
    assert res["decision"] == "carry" and res["carried"] == ["llm-review-high"]


_FORCE_RESET_MATRIX = (
    ".github/workflows/ci.yml", ".github/actions/setup/action.yml", "Makefile", "sub/Makefile", "makefile", "GNUmakefile",
    "conftest.py", "tests/conftest.py", "pyproject.toml", "pytest.ini", "setup.cfg", "requirements.txt", "requirements-ci.txt",
    "pkg/requirements-dev.txt", "uv.lock", "sub/poetry.lock", "package-lock.json", "npm-shrinkwrap.json", "pnpm-lock.yaml",
    "go.sum", "scripts/gearbox-classify.py", "scripts/deploy.pathspec", "scripts/codex_supervised.py", "scripts/codex_watchdog.py",
    ".claude/eval-gates.json", "pkg/.claude/eval-gates.json", "pkg/.claude/eval-gates.local.json",
    "skills/plan-execute/references/eval-gates.default.json", "_bmad/core/tasks/review-adversarial-general.xml",
    "model-routing.yaml", "CLAUDE.md", "skills/foo/CLAUDE.md", "claude.md", "CLAUDE.local.md", "pkg/CLAUDE.local.md",
    "AGENTS.md", "pkg/AGENTS.md", "rules/sec.md", ".claude/rules/r1.md", "pkg/.claude/rules/r2.md", "pkg/rules/review.md",
    ".review-exclude", "sub/.review-exclude", "githooks/pre-commit", "settings.json", ".claude/settings.json",
    ".claude/Settings.json", ".claude/settings.local.json", "pkg/.claude/settings.json", "pkg/settings.json",
    ".gitleaks.toml", ".gitleaksignore", "scripts/quality/check_file_sizes.py", "skills/plan-execute/references/auto-safety-contract.md",
    "commands/adversarial-review.md", "commands/bmad-review-adversarial-general.md", "commands/bmad-bmm-code-review.md",
    "commands/review.md", "references/adversarial-review/rubric.md", ".claude/commands/adversarial-review.md",
    ".claude/commands/review.md", "pkg/.claude/commands/adversarial-review.md", "skills/_shared/grill-adversarial-review.md",
    ".claude/skills/adversarial-review/SKILL.md", ".claude/skills/review-adversarial-general/SKILL.md",
    "skills/review-adversarial-general/SKILL.md", ".claude/skills/code-review/SKILL.md", "pkg/.claude/skills/code-review/SKILL.md",
    "skills/adversarial-review/SKILL.md", "skills/code-review/SKILL.md", ".claude/agents/epic-code-reviewer.md",
    "pkg/.claude/agents/reviewer.md", "agents/epic-code-reviewer.md",
    *(f"skills/plan-execute/scripts/{n}" for n in (
        "llm_review_gate.py", "llm_review_surface.py", "codex_review_backend.py", "codex_review_prompt.py",
        "codex_review_findings.schema.json", "codex_review_egress.py", "codex_review_events.py", "scoped_claude_review.py",
        "verifier_park.py", "review_context.py", "review_size_check.py", "review_finding_lines.py", "untrusted_block.py",
        "egress.py", "ssot_policy.py", "gitleaks_run.py", "empty_surface.py", "review_surface_guard.py", "proc_group.py",
        "safe_json.py", "latest_by_key.py", "gate_timing.py", "land_pr_carry.py", "land_answer.py", "auto_land.py")),
)


def test_force_reset_paths_matrix_fast() -> None:
    for path in _FORCE_RESET_MATRIX:
        assert lpc.force_reset_hits([path]) == [path], path
    assert lpc.force_reset_hits(["skills/unrelated/helper.py", "src/agents/worker.py", "docs/commands_help.md"]) == []


@pytest.mark.parametrize("path", [
    ".github/workflows/ci.yml", "sub/Makefile", "skills/plan-execute/scripts/llm_review_gate.py",
    "pkg/.claude/commands/adversarial-review.md", "pkg/.claude/rules/r2.md",
    "sub/poetry.lock", ".claude/settings.local.json",
])
def test_force_reset_paths_e2e(repo: PRRepo, path: str) -> None:
    st, _, _, _ = repo.seed_passed()
    content = '{"updated": true}\n' if path.endswith(".json") else "changed\n"
    repo.main_commit(path, content, f"touch {path}")
    base2, rev2, key2 = repo.sync_and_record(record_note="r2")
    st.update(base_sha=base2, reviewed_sha=rev2)
    verdict = lpc.decide(repo.plan_dir, repo.ctx, st, repo.gates, base2, repo.plan_tree, key2)
    assert verdict["decision"] == "reset" and verdict["reason"] == "force-reset-path"
    assert path in verdict["force_reset_hits"]


def test_commit_and_revert_of_force_reset_file_resets(repo: PRRepo) -> None:
    repo.main_commit("Makefile", "all:\n\t@true\n", "add Makefile")
    st, _, _, _ = repo.seed_passed()
    c1 = repo.main_commit("Makefile", "all:\n\t@echo changed\n", "edit Makefile")
    _g(repo.root, "revert", "--no-edit", c1)
    base2, rev2, key2 = repo.sync_and_record(record_note="r2")
    st.update(base_sha=base2, reviewed_sha=rev2)
    verdict = lpc.decide(repo.plan_dir, repo.ctx, st, repo.gates, base2, repo.plan_tree, key2)
    assert verdict["decision"] == "reset" and verdict["reason"] == "force-reset-path"
    assert "Makefile" in verdict["force_reset_hits"]


def test_root_commit_merge_in_range_scans_with_diff_tree_root(repo: PRRepo) -> None:
    st, _, _, _ = repo.seed_passed()
    _g(repo.root, "checkout", "--orphan", "orphan-side")
    _g(repo.root, "rm", "-rf", "-q", ".")
    _commit(repo.root, "GNUmakefile", "all:\n\t@true\n", "orphan root")
    _g(repo.root, "checkout", "-q", "main")
    _g(repo.root, "merge", "--allow-unrelated-histories", "--no-edit", "orphan-side")
    base2, rev2, key2 = repo.sync_and_record(record_note="r2")
    st.update(base_sha=base2, reviewed_sha=rev2)
    verdict = lpc.decide(repo.plan_dir, repo.ctx, st, repo.gates, base2, repo.plan_tree, key2)
    assert verdict["decision"] == "reset" and verdict["reason"] == "force-reset-path"


def test_mode_off_and_shadow_reset(repo: PRRepo, monkeypatch: pytest.MonkeyPatch) -> None:
    st, _, _, _ = repo.seed_passed()
    repo.main_commit("src/other.py", "X = 1\n", "unrelated")
    base2, rev2, key2 = repo.sync_and_record(record_note="r2")
    st.update(base_sha=base2, reviewed_sha=rev2)
    monkeypatch.setenv(lpc.MODE_ENV, "shadow")
    v_shadow = lpc.decide(repo.plan_dir, repo.ctx, st, repo.gates, base2, repo.plan_tree, key2)
    assert v_shadow["decision"] == "reset" and v_shadow["reason"] == "mode-shadow"
    assert v_shadow["shadow"] == {"decision": "carry", "reason": None}
    monkeypatch.setenv(lpc.MODE_ENV, "0")
    v_off = lpc.decide(repo.plan_dir, repo.ctx, st, repo.gates, base2, repo.plan_tree, key2)
    assert v_off["decision"] == "reset" and v_off["reason"] == "mode-off"


def test_ancestry_dirty_overlap_and_plan_mutations_reset(repo: PRRepo) -> None:
    repo.plan_commit("src/keep.py", "L1 = 99\nL2 = 2\nL3 = 3\nL4 = 4\nL5 = 5\n", "plan edits keep top")
    st, base1, _, _ = repo.seed_passed()
    # 1. base-unmoved
    v = lpc.decide(repo.plan_dir, repo.ctx, st, repo.gates, base1, repo.plan_tree, "k-new")
    assert v["decision"] == "reset" and v["reason"] == "base-unmoved"
    # 2. dirty-tree
    repo.main_commit("src/other.py", "O = 1\n", "unrelated")
    base2, rev2, key2 = repo.sync_and_record(record_note="r2")
    st.update(base_sha=base2, reviewed_sha=rev2)
    untracked = repo.plan_tree / "stray.tmp"
    untracked.write_text("dirty\n")
    v_dirty = lpc.decide(repo.plan_dir, repo.ctx, st, repo.gates, base2, repo.plan_tree, key2)
    untracked.unlink()
    assert v_dirty["decision"] == "reset" and v_dirty["reason"] == "dirty-tree" and v_dirty["basis"] is None
    st_dirty = json.loads(json.dumps(st))
    lpc.apply_carry(repo.plan_dir, repo.ctx, st_dirty, repo.gates, key2, v_dirty)
    assert "carry_basis" not in st_dirty
    # 3. not-ancestor (old_base is ahead of new_base)
    st_fake = {**st, "carry_basis": {**st["carry_basis"], "base_sha": rev2}}
    v_anc = lpc.decide(repo.plan_dir, repo.ctx, st_fake, repo.gates, base2, repo.plan_tree, key2)
    assert v_anc["decision"] == "reset" and v_anc["reason"] == "not-ancestor"
    # 4. plan-path-touched (clean non-conflicting main edit on plan's touched file)
    st2, _, _, _ = repo.seed_passed()
    repo.main_commit("src/keep.py", "L1 = 1\nL2 = 2\nL3 = 3\nL4 = 4\nL5 = 55\n", "main edits keep bottom")
    base3, rev3, key3 = repo.sync_and_record(record_note="r3")
    st2.update(base_sha=base3, reviewed_sha=rev3)
    v_ov = lpc.decide(repo.plan_dir, repo.ctx, st2, repo.gates, base3, repo.plan_tree, key3)
    assert v_ov["decision"] == "reset" and v_ov["reason"] == "plan-path-touched"


def _seed_blob_kind(repo: PRRepo, tmp_path: Path, kind: str) -> None:
    if kind == "binary":
        repo.plan_commit("assets/img.bin", b"\x00\x01\x02\xff", "add bin")
    elif kind == "exec":
        repo.plan_commit("scripts/run.sh", "#!/bin/sh\necho hi\n", "add sh")
    elif kind == "symlink":
        repo.plan_commit("links/ref.txt", "target.txt", "add regular")
    elif kind == "gitlink":
        sub = tmp_path / "subrepo"
        sub.mkdir()
        _g(sub, "init", "-q", "-b", "main")
        _g(sub, "config", "user.email", "t@t")
        _g(sub, "config", "user.name", "t")
        s1 = _commit(sub, "x.txt", "1\n", "sub1")
        (repo.plan_tree / "vendor/sub").mkdir(parents=True, exist_ok=True)
        _g(repo.plan_tree, "update-index", "--add", "--cacheinfo", f"160000,{s1},vendor/sub")
        _g(repo.plan_tree, "commit", "-q", "-m", "add gitlink")
    elif kind == "delete":
        repo.plan_commit("src/keep.py", "L1 = 2\n", "edit keep")


def _mutate_blob_kind(repo: PRRepo, tmp_path: Path, kind: str) -> None:
    if kind == "binary":
        repo.plan_commit("assets/img.bin", b"\x00\x01\x03\xff", "flip bin byte")
    elif kind == "exec":
        os.chmod(repo.plan_tree / "scripts/run.sh", 0o755)
        _g(repo.plan_tree, "add", "--", "scripts/run.sh")
        _g(repo.plan_tree, "commit", "-q", "-m", "chmod +x")
    elif kind == "symlink":
        (repo.plan_tree / "links/ref.txt").unlink()
        os.symlink("target.txt", repo.plan_tree / "links/ref.txt")
        _g(repo.plan_tree, "add", "--", "links/ref.txt")
        _g(repo.plan_tree, "commit", "-q", "-m", "replace with symlink")
    elif kind == "gitlink":
        s2 = _commit(tmp_path / "subrepo", "x.txt", "2\n", "sub2")
        _g(repo.plan_tree, "update-index", "--add", "--cacheinfo", f"160000,{s2},vendor/sub")
        _g(repo.plan_tree, "commit", "-q", "-m", "bump gitlink")
    elif kind == "delete":
        _g(repo.plan_tree, "rm", "-q", "src/keep.py")
        _g(repo.plan_tree, "commit", "-q", "-m", "delete keep")
    elif kind == "whitespace":
        repo.plan_commit("src/plan_work.py", "def work():\n        return 1\n", "reindent")


@pytest.mark.parametrize("kind", ["binary", "exec", "symlink", "gitlink", "delete", "whitespace"])
def test_blob_mode_and_binary_flips_reset(repo: PRRepo, tmp_path: Path, kind: str) -> None:
    _seed_blob_kind(repo, tmp_path, kind)
    st, _, _, _ = repo.seed_passed()
    repo.main_commit("src/unrelated.py", "U = 1\n", "unrelated")
    base_ok, rev_ok, key_ok = repo.sync_and_record(record_note="r-ok")
    v_ok = lpc.decide(repo.plan_dir, repo.ctx, {**st, "base_sha": base_ok, "reviewed_sha": rev_ok},
                      repo.gates, base_ok, repo.plan_tree, key_ok)
    assert v_ok["decision"] == "carry"
    st_base_mut = {**st, "base_sha": base_ok, "reviewed_sha": rev_ok,
                   "carry_basis": {**st["carry_basis"], "plan_blobs_base": {**st["carry_basis"]["plan_blobs_base"],
                                                                            "src/plan_work.py": ["100644", "0" * 40]}}}
    v_base = lpc.decide(repo.plan_dir, repo.ctx, st_base_mut, repo.gates, base_ok, repo.plan_tree, key_ok)
    assert v_base["decision"] == "reset" and v_base["reason"] == "blob-base"
    repo.main_commit("src/unrelated2.py", "U = 2\n", "unrelated 2")
    _mutate_blob_kind(repo, tmp_path, kind)
    base2, rev2, key2 = repo.sync_and_record(record_note="r2")
    st.update(base_sha=base2, reviewed_sha=rev2)
    verdict = lpc.decide(repo.plan_dir, repo.ctx, st, repo.gates, base2, repo.plan_tree, key2)
    assert verdict["decision"] == "reset"
    assert verdict["basis"]["plan_blobs_head"] != st["carry_basis"]["plan_blobs_head"]
    assert verdict["reason"] == ("blob-head" if kind == "whitespace" else verdict["reason"])
    assert verdict["reason"] in ("blob-head", "patch-id")


def test_external_ssot_registry_harness_and_verifier_changes_reset(repo: PRRepo, monkeypatch: pytest.MonkeyPatch) -> None:
    st, _, _, _ = repo.seed_passed()
    repo.main_commit("src/other.py", "O = 1\n", "unrelated")
    base2, rev2, key2 = repo.sync_and_record(record_note="r2")
    st.update(base_sha=base2, reviewed_sha=rev2)
    orig_ssot = repo.ssot.read_text()
    repo.ssot.write_text(orig_ssot + "# updated externally\n")
    v_ssot = lpc.decide(repo.plan_dir, repo.ctx, st, repo.gates, base2, repo.plan_tree, key2)
    assert v_ssot["decision"] == "reset" and v_ssot["reason"] == "routing-ssot"
    monkeypatch.setenv("PLAN_EXECUTE_ROUTING_SSOT", str(repo.ssot.parent / "missing.yaml"))
    v_miss = lpc.decide(repo.plan_dir, repo.ctx, st, repo.gates, base2, repo.plan_tree, key2)
    assert v_miss["decision"] == "reset" and v_miss["reason"] == "routing-ssot"
    monkeypatch.setenv("PLAN_EXECUTE_ROUTING_SSOT", str(repo.ssot))
    repo.ssot.write_text(orig_ssot)
    monkeypatch.setattr(lpc.al, "claude_verifier_allowed", lambda _cwd: True)
    v_cv = lpc.decide(repo.plan_dir, repo.ctx, st, repo.gates, base2, repo.plan_tree, key2)
    assert v_cv["decision"] == "reset" and v_cv["reason"] == "claude-verifier-allowed"
    monkeypatch.undo()
    monkeypatch.setenv("PLAN_EXECUTE_ROUTING_SSOT", str(repo.ssot))
    (repo.plan_dir / "run.ndjson").write_text(json.dumps({"event": "dispatch_started", "session_ids": ["s01"], "harness": "codex"}) + "\n")
    v_har = lpc.decide(repo.plan_dir, repo.ctx, st, repo.gates, base2, repo.plan_tree, key2)
    assert v_har["decision"] == "reset" and v_har["reason"] == "land-harness"
    (repo.plan_dir / "run.ndjson").unlink()
    (repo.root / ".claude" / "eval-gates.json").write_text('{"local": true}\n')
    v_reg = lpc.decide(repo.plan_dir, repo.ctx, st, repo.gates, base2, repo.plan_tree, key2)
    assert v_reg["decision"] == "reset" and v_reg["reason"] == "outer-registry"
    (repo.root / ".claude" / "eval-gates.json").unlink()
    (repo.root / ".claude" / "eval-gates.json").symlink_to(repo.root / "missing-registry.json")
    v_reg_sym = lpc.decide(repo.plan_dir, repo.ctx, st, repo.gates, base2, repo.plan_tree, key2)
    assert v_reg_sym["decision"] == "reset" and v_reg_sym["reason"] == "outer-registry"
    (repo.root / ".claude" / "eval-gates.json").unlink()
    (repo.root / ".claude" / "eval-gates.json").write_text("{}\n")
    mutated = [(gid, {**g, "timeout": 9999}) if gid == "llm-review-high" else (gid, g) for gid, g in repo.gates]
    v_gs = lpc.decide(repo.plan_dir, repo.ctx, st, mutated, base2, repo.plan_tree, key2)
    assert v_gs["decision"] == "reset" and v_gs["reason"] == "gate-set-digest"


def test_allowlist_and_stale_or_blocking_records_never_carry(repo: PRRepo) -> None:
    st, _, _, key1 = repo.seed_passed()
    stale_key = "stale:pre-repair:key"
    ok_g = {"kind": "argv", "argv": ["python3", "llm_review_gate.py"], "env_allowlist": ENV_ALLOW}
    spoof_ids = ("llm-review-blocking", "llm-review-findings", "llm-review-bad-num", "llm-review-float-bf",
                 "llm-review-float-fc", "llm-review-bool-fc", "llm-review-bad-cn", "llm-review-bool-cn",
                 "llm-review-stale", "cross-family-review-blocked")
    spoof_gates = [
        *repo.gates,
        ("llm-review-no-script", {"kind": "argv", "argv": ["pytest", "-q"], "env_allowlist": ENV_ALLOW}),
        ("llm-review-no-exclude", {"kind": "argv", "argv": ["python3", "llm_review_gate.py"], "env_allowlist": [rvs.BASE_ENV]}),
        ("llm-review-pytest-spoof", {"kind": "argv", "argv": ["pytest", "skills/plan-execute/scripts/test_llm_review_gate.py"], "env_allowlist": ENV_ALLOW}),
        *((gid, ok_g) for gid in spoof_ids),
    ]
    st["carry_basis"]["gate_set_digest"] = lgt._gate_set_digest(spoof_gates)
    st["argv_gates"].update({
        "llm-review-no-script": {"outcome": "pass", "findings_count": 0, "gate_key": key1},
        "llm-review-no-exclude": {"outcome": "pass", "findings_count": 0, "gate_key": key1},
        "llm-review-blocking": {"outcome": "pass", "findings_count": 0, "blocking_findings": 1, "gate_key": key1},
        "llm-review-findings": {"outcome": "pass", "findings_count": 2, "blocking_findings": 0, "gate_key": key1},
        "llm-review-bad-num": {"outcome": "pass", "findings_count": "bad", "gate_key": key1},
        "llm-review-float-bf": {"outcome": "pass", "findings_count": 0, "blocking_findings": 0.5, "gate_key": key1},
        "llm-review-float-fc": {"outcome": "pass", "findings_count": 0.5, "blocking_findings": 0, "gate_key": key1},
        "llm-review-bool-fc": {"outcome": "pass", "findings_count": False, "blocking_findings": True, "gate_key": key1},
        "llm-review-bad-cn": {"outcome": "pass", "findings_count": 0, "carried_n": "oops", "gate_key": key1},
        "llm-review-bool-cn": {"outcome": "pass", "findings_count": 0, "carried_n": True, "gate_key": key1},
        "llm-review-pytest-spoof": {"outcome": "pass", "findings_count": 0, "gate_key": key1},
        "llm-review-stale": {"outcome": "pass", "findings_count": 0, "gate_key": stale_key},
    })
    st["skill_gates"]["adversarial-review"] = {"outcome": "pass", "findings_count": 0, "gate_key": stale_key}
    st["on_box_gates"].update({"code-review-gate": {"outcome": lpc.VERIFIED_ON_BOX, "gate_key": key1},
                               "test-orchestrate": {"outcome": lpc.VERIFIED_ON_BOX, "gate_key": key1},
                               "cross-family-review-blocked": {"outcome": lgt.BLOCKED, "gate_key": key1}})
    repo.main_commit("src/other.py", "O = 3\n", "unrelated")
    base2, rev2, key2 = repo.sync_and_record(record_note="r2")
    st.update(base_sha=base2, reviewed_sha=rev2)
    res = lpc.prepare_gates(repo.plan_dir, repo.ctx, st, spoof_gates, base2, {"land_path": str(repo.plan_tree)}, key2)
    assert res["decision"] == "carry"
    assert res["carried"] == ["cross-family-review-high", "llm-review-high", "review-adversarial-general"]
    for forbidden in ("ci-check", "code-review-gate", "full-suite-gate", "land-tests", "plan-execute-port-coverage",
                      "test-orchestrate", "eval-smoke-baseline", "adversarial-review", "llm-review-no-script",
                      "llm-review-no-exclude", "llm-review-pytest-spoof", *spoof_ids):
        assert forbidden not in res["carried"] and forbidden in res["rerun"]


def test_llm_review_argv_strict_positive_and_bypasses() -> None:
    bad_argvs = (
        ["pytest", "skills/plan-execute/scripts/test_llm_review_gate.py"], ["python3", "skills/plan-execute/scripts/test_llm_review_gate.py"],
        ["python3", "-m", "pytest", "llm_review_gate.py"], ["python3", "-m", "unittest", "llm_review_gate.py"],
        ["python3", "-c", "x=1", "llm_review_gate.py"], ["python3", "-W", "ignore", "llm_review_gate.py"],
        ["python3", "-X", "dev", "llm_review_gate.py"], ["python3", "scripts/run_tests.py", "llm_review_gate.py"],
        ["sh", "-c", "make check; # llm_review_gate.py"], ["sh", "-c", "make test && python3 x/llm_review_gate.py"],
        ["sh", "-c", "echo llm_review_gate.py"], ["/bin/sh", "-c", "python3 x/llm_review_gate.py; make test"],
        ["/bin/sh", "-c", "python3 x/llm_review_gate.py | cat"], ["/bin/sh", "-c", "python3 x/llm_review_gate.py > out"],
        ["/bin/sh", "-c", "python3 x/llm_review_gate.py $(id)"], ["/bin/sh", "-c", "python3 x/llm_review_gate.py `id`"],
        ["/bin/sh", "-c", "python3 x/llm_review_gate.py\nmake test"], ["/bin/sh", "-c", "python3 x/llm_review_gate.py --level\nmake test"],
        ["/bin/sh", "-c", "python3 x/llm_review_gate.py", "extra"], ["env", "python3", "-c", "x=1; import pytest", "llm_review_gate.py"],
        ["env", "-S", "python3 llm_review_gate.py"], ["env", "-C", "/tmp", "python3", "llm_review_gate.py"],
        ["env", "-u", "HOME", "python3", "llm_review_gate.py"], ["env", "FOO=1"], ["/usr/bin/env", "pytest", "llm_review_gate.py"],
    )
    for bad_argv in bad_argvs:
        assert not lpc.is_carryable_review_gate("llm-review-x", {"kind": "argv", "argv": bad_argv, "env_allowlist": ENV_ALLOW}), bad_argv
    for good_argv in (["/usr/bin/env", "FOO=1", "--", "python3", "-uB", "skills/plan-execute/scripts/llm_review_gate.py", "--level", "high"],
                      ["/bin/sh", "-c", "exec python3 -B skills/plan-execute/scripts/llm_review_gate.py --level=high"]):
        assert lpc.is_carryable_review_gate("llm-review-x", {"kind": "argv", "argv": good_argv, "env_allowlist": ENV_ALLOW}), good_argv
    for bad_allow in ("PLAN_EXECUTE_REVIEW_BASE", 123, [1, 2], {"a": 1}, None):
        assert not lpc.is_carryable_review_gate("llm-review-x", {"kind": "argv", "argv": ["python3", "llm_review_gate.py"], "env_allowlist": bad_allow})
    assert not lpc.is_carryable_review_gate("test-orchestrate", {"kind": "skill", "skill": "adversarial-review"})
    assert not lpc.is_carryable_review_gate("code-review-gate", {"kind": "skill", "skill": "adversarial-review"})


def test_real_registries_allowlist_matches_only_review_gates() -> None:
    repo_root = SCRIPTS.parents[2]
    for rel in (".claude/eval-gates.json", "skills/plan-execute/references/eval-gates.default.json"):
        reg = json.loads((repo_root / rel).read_text())
        for gid, g in reg.items():
            expected = gid.startswith(("llm-review-", "cross-family-review-")) or gid == "adversarial-review"
            assert lpc.is_carryable_review_gate(gid, g) is expected, (rel, gid)


def test_git_errors_and_legacy_state_fail_closed_and_no_verify_pass_delegation(repo: PRRepo) -> None:
    st, _, _, _ = repo.seed_passed()
    st["on_box_hold"] = ["cross-family-review-high"]
    st["on_box_hold_causes"] = {"cross-family-review-high": "cross_family"}
    v_err = lpc.decide(repo.plan_dir, repo.ctx, st, repo.gates, "0" * 40, repo.plan_tree, "k-err")
    assert v_err["decision"] == "reset" and v_err["reason"] == "git-error" and v_err["basis"] is None
    lpc.apply_carry(repo.plan_dir, repo.ctx, st, repo.gates, "k-err", v_err)
    assert st["argv_gates"] == {} and st["skill_gates"] == {} and st["on_box_gates"] == {}
    assert "carry_basis" not in st
    assert st["on_box_hold"] == ["cross-family-review-high"]
    assert st["on_box_hold_causes"] == {"cross-family-review-high": "cross_family"}
    os.symlink("src/base.py", repo.root / ".review-exclude")
    _g(repo.root, "add", "--", ".review-exclude")
    _g(repo.root, "commit", "-q", "-m", "symlink review-exclude")
    base_bad, rev_bad, key_bad = repo.sync_and_record(record_note="r-bad")
    v_sym = lpc.decide(repo.plan_dir, repo.ctx, {"reviewed_sha": rev_bad}, repo.gates, base_bad, repo.plan_tree, key_bad)
    assert v_sym["decision"] == "reset" and v_sym["reason"] == "git-error"
    src = (SCRIPTS / "land_pr_carry.py").read_text()
    assert "is_review_gate" not in src
    assert "lgt._base_excludes" not in src


def test_llm_review_gate_import_closure_all_force_reset() -> None:
    repo_root = SCRIPTS.parents[2]
    local_mods = {p.stem: str(p.relative_to(repo_root))
                  for d in (repo_root / "skills/plan-execute/scripts", repo_root / "scripts")
                  for p in d.glob("*.py")}
    seen: set[str] = set()
    stack = ["skills/plan-execute/scripts/llm_review_gate.py"]
    while stack:
        rel = stack.pop()
        if rel in seen:
            continue
        seen.add(rel)
        tree = ast.parse((repo_root / rel).read_text())
        for node in ast.walk(tree):
            names = ([a.name.split(".")[0] for a in node.names] if isinstance(node, ast.Import)
                     else [node.module.split(".")[0]] if isinstance(node, ast.ImportFrom) and node.module else [])
            stack.extend(local_mods[n] for n in names if n in local_mods and local_mods[n] not in seen)
    closure = sorted(seen)
    assert len(closure) >= 20
    assert "skills/plan-execute/scripts/egress.py" in closure
    assert "skills/plan-execute/scripts/gitleaks_run.py" in closure
    assert "skills/plan-execute/scripts/ssot_policy.py" in closure
    assert "scripts/resolve_route.py" in closure
    assert lpc.force_reset_hits(closure) == closure


def test_force_reset_case_folded_and_directory_entries(repo: PRRepo) -> None:
    folded = ["makefile", "sub/makefile", "claude.md", "pkg/agents.md", ".claude/Settings.json",
              ".Github/workflows/ci.yml", ".GITHUB/ACTIONS/a.yml", "PKG/.CLAUDE/RULES/r.md"]
    assert lpc.force_reset_hits(folded) == sorted(folded)
    dirs = [".github/workflows", ".github/actions", "rules", "githooks", "scripts/quality", "commands", "agents",
            "references/adversarial-review", "skills/adversarial-review", "skills/plan-execute/references",
            ".claude/commands", "pkg/.claude/commands", ".claude/skills", "pkg/.claude/agents", ".claude/rules", "pkg/.claude/rules"]
    assert lpc.force_reset_hits(dirs) == sorted(dirs)
    st, _, _, _ = repo.seed_passed()
    (repo.root / "pkg" / ".claude").mkdir(parents=True)
    os.symlink("/tmp/rules-target", repo.root / "pkg" / ".claude" / "rules")
    _g(repo.root, "add", "--", "pkg/.claude/rules")
    _g(repo.root, "commit", "-q", "-m", "symlink rules dir")
    base2, rev2, key2 = repo.sync_and_record(record_note="r2")
    st.update(base_sha=base2, reviewed_sha=rev2)
    verdict = lpc.decide(repo.plan_dir, repo.ctx, st, repo.gates, base2, repo.plan_tree, key2)
    assert verdict["decision"] == "reset" and verdict["reason"] == "force-reset-path"
    assert "pkg/.claude/rules" in verdict["force_reset_hits"]


def test_nested_rules_and_package_lock_reset_carried_reviews(repo: PRRepo) -> None:
    paths = ["pkg/rules/review.md", "pkg/rules", "package-lock.json", "npm-shrinkwrap.json",
             "pnpm-lock.yaml", "go.sum", "sub/yarn.lock"]
    assert lpc.force_reset_hits(paths) == sorted(paths)
    assert lpc.force_reset_hits(["src/business_rules.py", "docs/rules_guide.md"]) == []
    cases = [("pkg/rules/review.md", "# r\n"), ("package-lock.json", '{"v":3}\n'), ("npm-shrinkwrap.json", '{"v":3}\n'),
             ("pnpm-lock.yaml", "lockfileVersion: '9.0'\n"), ("go.sum", "m v1 h1:a=\n"), ("sub/yarn.lock", "# yarn\n")]
    for i, (rel, body) in enumerate(cases):
        st, _, _, _ = repo.seed_passed()
        repo.main_commit(f"docs/disjoint_{i}.md", f"ok {i}\n", f"d{i}")
        repo.main_commit(rel, body, f"touch {rel}")
        b, r, k = repo.sync_and_record(record_note=f"re{i}")
        st.update(base_sha=b, reviewed_sha=r)
        res = lpc.prepare_gates(repo.plan_dir, repo.ctx, st, repo.gates, b, {"land_path": str(repo.plan_tree)}, k)
        assert res["decision"] == "reset" and res["reason"] == "force-reset-path" and res["carried"] == [] and rel in res["force_reset_hits"], rel
    st_s, _, _, _ = repo.seed_passed()
    (repo.root / "sympkg").mkdir(exist_ok=True)
    os.symlink("other", repo.root / "sympkg" / "rules")
    _g(repo.root, "add", "--", "sympkg/rules")
    _g(repo.root, "commit", "-q", "-m", "nested rules symlink")
    bs, rs, ks = repo.sync_and_record(record_note="r-sym")
    st_s.update(base_sha=bs, reviewed_sha=rs)
    res_s = lpc.prepare_gates(repo.plan_dir, repo.ctx, st_s, repo.gates, bs, {"land_path": str(repo.plan_tree)}, ks)
    assert res_s["decision"] == "reset" and res_s["reason"] == "force-reset-path" and res_s["carried"] == []

def test_disjoint_non_force_reset_commit_and_revert(repo: PRRepo) -> None:
    def _commit_revert_check(rel: str, body: str, note: str) -> dict[str, Any]:
        st, _, _, _ = repo.seed_passed()
        c = repo.main_commit(rel, body, note)
        _g(repo.root, "revert", "--no-edit", c)
        b, r, k = repo.sync_and_record(record_note=note)
        st.update(base_sha=b, reviewed_sha=r)
        return lpc.prepare_gates(repo.plan_dir, repo.ctx, st, repo.gates, b, {"land_path": str(repo.plan_tree)}, k)
    res = _commit_revert_check("docs/unrelated_note.md", "hello\n", "r-disjoint")
    assert res["decision"] == "carry" and res["reason"] is None and {"llm-review-high", "adversarial-review"} <= set(res["carried"])
    res_fr = _commit_revert_check("pkg/rules/temp.md", "tmp\n", "r-fr")
    assert res_fr["decision"] == "reset" and res_fr["reason"] == "force-reset-path" and res_fr["carried"] == []
    repo.plan_commit("src/keep.py", "L1 = 99\nL2 = 2\nL3 = 3\nL4 = 4\nL5 = 5\n", "plan edits keep")
    res_pl = _commit_revert_check("src/keep.py", "L1 = 1\nL2 = 2\nL3 = 3\nL4 = 4\nL5 = 50\n", "r-pl")
    assert res_pl["decision"] == "reset" and res_pl["reason"] == "plan-path-touched" and res_pl["carried"] == []


def test_stale_carry_basis_does_not_revive_pre_repair_records(repo: PRRepo) -> None:
    st, _, _, key1 = repo.seed_passed()
    repo.main_commit("src/other.py", "O = 4\n", "unrelated move")
    base2, rev2, key3 = repo.sync_and_record(record_note="r2")
    st.update(base_sha=base2, reviewed_sha=rev2)
    for bad_prior in ("k2-post-repair", None, ""):
        st_case = json.loads(json.dumps(st))
        if bad_prior is None:
            st_case.pop("gate_key", None)
        else:
            st_case["gate_key"] = bad_prior
        verdict = lpc.decide(repo.plan_dir, repo.ctx, st_case, repo.gates, base2, repo.plan_tree, key3)
        assert verdict["decision"] == "reset" and verdict["reason"] == "stale-basis", bad_prior
        st_direct = json.loads(json.dumps(st_case))
        forced = lpc.apply_carry(repo.plan_dir, repo.ctx, st_direct, repo.gates, key3,
                                 {**verdict, "decision": "carry", "reason": None})
        assert forced["decision"] == "reset" and forced["reason"] == "stale-basis" and forced["carried"] == []
        assert st_direct["argv_gates"] == {} and st_direct["skill_gates"] == {}
    st["gate_key"] = "k2-post-repair"
    res = lpc.prepare_gates(repo.plan_dir, repo.ctx, st, repo.gates, base2, {"land_path": str(repo.plan_tree)}, key3)
    assert res["decision"] == "reset" and res["reason"] == "stale-basis" and res["carried"] == []
    assert st["carry_basis"]["gate_key"] == key3 and key1 != key3


def test_file_to_directory_ancestor_descendant_overlap_resets(repo: PRRepo) -> None:
    repo.plan_commit("nested/a.py", "A = 1\n", "plan nested file")
    st, _, _, _ = repo.seed_passed()
    c1 = repo.main_commit("src/plan_work.py/child.txt", "child\n", "dir at plan file")
    _g(repo.root, "revert", "--no-edit", c1)
    base2, rev2, key2 = repo.sync_and_record(record_note="r2")
    st.update(base_sha=base2, reviewed_sha=rev2)
    v1 = lpc.decide(repo.plan_dir, repo.ctx, st, repo.gates, base2, repo.plan_tree, key2)
    assert v1["decision"] == "reset" and v1["reason"] == "plan-path-touched"
    st2, _, _, _ = repo.seed_passed()
    c2 = repo.main_commit("nested", "file-at-dir\n", "file at plan ancestor dir")
    _g(repo.root, "revert", "--no-edit", c2)
    base3, rev3, key3 = repo.sync_and_record(record_note="r3")
    st2.update(base_sha=base3, reviewed_sha=rev3)
    v2 = lpc.decide(repo.plan_dir, repo.ctx, st2, repo.gates, base3, repo.plan_tree, key3)
    assert v2["decision"] == "reset" and v2["reason"] == "plan-path-touched"


def test_same_key_resume_never_backfills_basis_over_existing_records(repo: PRRepo) -> None:
    st, base1, _, key1 = repo.seed_passed()
    st["carry_basis"] = {"bad": True}
    res = lpc.prepare_gates(repo.plan_dir, repo.ctx, st, repo.gates, base1, {"land_path": str(repo.plan_tree)}, key1)
    assert res["decision"] == "noop" and "carry_basis" not in st
    repo.main_commit("src/other.py", "O = 5\n", "unrelated")
    base2, rev2, key2 = repo.sync_and_record(record_note="r2")
    st.update(base_sha=base2, reviewed_sha=rev2)
    res2 = lpc.prepare_gates(repo.plan_dir, repo.ctx, st, repo.gates, base2, {"land_path": str(repo.plan_tree)}, key2)
    assert res2["decision"] == "reset" and res2["reason"] == "no-basis" and res2["carried"] == []
    st_empty: dict[str, Any] = {"base_sha": base2, "reviewed_sha": rev2, "gate_key": key2,
                                "skill_gates": {}, "argv_gates": {}, "on_box_gates": {}}
    stray = repo.plan_tree / "dirty.tmp"
    stray.write_text("x\n")
    lpc.prepare_gates(repo.plan_dir, repo.ctx, st_empty, repo.gates, base2, {"land_path": str(repo.plan_tree)}, key2)
    stray.unlink()
    assert "carry_basis" not in st_empty
    lpc.prepare_gates(repo.plan_dir, repo.ctx, st_empty, repo.gates, base2, {"land_path": str(repo.plan_tree)}, key2)
    assert st_empty["carry_basis"]["gate_key"] == key2


def test_outer_registry_not_a_directory_and_empty_plan_paths_reset(repo: PRRepo) -> None:
    st, _, _, _ = repo.seed_passed()
    repo.main_commit("src/other.py", "O = 6\n", "unrelated")
    base2, rev2, key2 = repo.sync_and_record(record_note="r2")
    st.update(base_sha=base2, reviewed_sha=rev2)
    shutil.rmtree(repo.root / ".claude")
    (repo.root / ".claude").write_text("not a dir\n")
    assert lpc._outer_registry_digest(repo.plan_dir) is None
    v_nad = lpc.decide(repo.plan_dir, repo.ctx, st, repo.gates, base2, repo.plan_tree, key2)
    assert v_nad["decision"] == "reset" and v_nad["reason"] == "outer-registry"
    (repo.root / ".claude").unlink()
    (repo.root / ".claude").mkdir()
    (repo.root / ".claude" / "eval-gates.json").write_text("{}\n")
    _g(repo.plan_tree, "rm", "-q", "src/plan_work.py")
    _g(repo.plan_tree, "commit", "-q", "-m", "drop plan work")
    st_empty_p, _, _, _ = repo.seed_passed()
    assert st_empty_p["carry_basis"]["plan_paths"] == []
    repo.main_commit("src/other2.py", "O = 7\n", "unrelated 2")
    base3, rev3, key3 = repo.sync_and_record(record_note="r3")
    st_empty_p.update(base_sha=base3, reviewed_sha=rev3)
    v_ep = lpc.decide(repo.plan_dir, repo.ctx, st_empty_p, repo.gates, base3, repo.plan_tree, key3)
    assert v_ep["decision"] == "reset" and v_ep["reason"] == "empty-plan-paths"


def test_mode_off_short_circuits_without_calling_basis(repo: PRRepo, monkeypatch: pytest.MonkeyPatch) -> None:
    st, base1, rev1, key1 = repo.seed_passed()
    monkeypatch.setenv(lpc.MODE_ENV, "off")
    monkeypatch.setattr(lpc, "basis", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("basis called in mode=off")))
    v_off = lpc.decide(repo.plan_dir, repo.ctx, st, repo.gates, base1, repo.plan_tree, "k-new")
    assert v_off["decision"] == "reset" and v_off["reason"] == "mode-off" and v_off["basis"] is None
    st_same = {"base_sha": base1, "reviewed_sha": rev1, "gate_key": key1, "carry_basis": {"bad": True}}
    res_same = lpc.prepare_gates(repo.plan_dir, repo.ctx, st_same, repo.gates, base1, {"land_path": str(repo.plan_tree)}, key1)
    assert res_same["decision"] == "noop" and res_same["mode"] == "off" and "carry_basis" not in st_same


def test_porcelain_flags_and_reset_preserves_on_box_gates_into_hold(repo: PRRepo) -> None:
    st, _, _, _ = repo.seed_passed()
    _g(repo.plan_tree, "config", "diff.relative", "true")
    _g(repo.plan_tree, "config", "diff.external", "/bin/false")
    repo.main_commit("src/other.py", "O = 8\n", "unrelated")
    base2, rev2, key2 = repo.sync_and_record(record_note="r2")
    st.update(base_sha=base2, reviewed_sha=rev2)
    deep = repo.plan_tree / "untracked_dir" / "sub" / "file.txt"
    deep.parent.mkdir(parents=True)
    deep.write_text("hidden\n")
    v_dirty = lpc.decide(repo.plan_dir, repo.ctx, st, repo.gates, base2, repo.plan_tree, key2)
    shutil.rmtree(repo.plan_tree / "untracked_dir")
    assert v_dirty["decision"] == "reset" and v_dirty["reason"] == "dirty-tree"
    v_ok = lpc.decide(repo.plan_dir, repo.ctx, st, repo.gates, base2, repo.plan_tree, key2)
    assert v_ok["decision"] == "carry"
    assert "on_box_hold" not in st and "cross-family-review-high" in st["on_box_gates"]
    res_reset = lpc.apply_carry(repo.plan_dir, repo.ctx, st, repo.gates, key2, v_dirty)
    assert res_reset["decision"] == "reset" and st["on_box_gates"] == {} and "carry_basis" not in st
    assert st["on_box_hold"] == ["cross-family-review-high"]


def test_gitlink_still_resets_under_ignore_submodules_all(repo: PRRepo, tmp_path: Path) -> None:
    _seed_blob_kind(repo, tmp_path, "gitlink")
    _g(repo.root, "config", "diff.ignoreSubmodules", "all")
    _g(repo.plan_tree, "config", "diff.ignoreSubmodules", "all")
    st, _, _, _ = repo.seed_passed()
    assert "vendor/sub" in st["carry_basis"]["plan_paths"]
    repo.main_commit("src/unrelated.py", "U = 1\n", "unrelated")
    _mutate_blob_kind(repo, tmp_path, "gitlink")
    base2, rev2, key2 = repo.sync_and_record(record_note="r2")
    st.update(base_sha=base2, reviewed_sha=rev2)
    verdict = lpc.decide(repo.plan_dir, repo.ctx, st, repo.gates, base2, repo.plan_tree, key2)
    assert verdict["decision"] == "reset" and verdict["reason"] in ("blob-head", "patch-id")
    # Also verify range scan sees a main-side gitlink change under diff.ignoreSubmodules=all
    s3 = _commit(tmp_path / "subrepo", "x.txt", "3\n", "sub3")
    st2, _, _, _ = repo.seed_passed()
    (repo.root / "rules").mkdir(exist_ok=True)
    _g(repo.root, "update-index", "--add", "--cacheinfo", f"160000,{s3},rules/sub")
    _g(repo.root, "commit", "-q", "-m", "main adds force-reset gitlink")
    base3, rev3, key3 = repo.sync_and_record(record_note="r3")
    st2.update(base_sha=base3, reviewed_sha=rev3)
    v3 = lpc.decide(repo.plan_dir, repo.ctx, st2, repo.gates, base3, repo.plan_tree, key3)
    assert v3["decision"] == "reset" and v3["reason"] == "force-reset-path" and "rules/sub" in v3["force_reset_hits"]


def test_outer_registry_read_race_after_lstat_fails_closed(repo: PRRepo, monkeypatch: pytest.MonkeyPatch) -> None:
    st, _, _, _ = repo.seed_passed()
    repo.main_commit("src/other.py", "O = 9\n", "unrelated")
    base2, rev2, key2 = repo.sync_and_record(record_note="r2")
    st.update(base_sha=base2, reviewed_sha=rev2)
    target = (repo.root / ".claude" / "eval-gates.json").resolve()
    orig_read = Path.read_bytes
    def flaky_read(self: Path) -> bytes:
        if self.resolve() == target:
            raise FileNotFoundError("vanished after lstat")
        return orig_read(self)
    monkeypatch.setattr(Path, "read_bytes", flaky_read)
    assert lpc._outer_registry_digest(repo.plan_dir) is None
    verdict = lpc.decide(repo.plan_dir, repo.ctx, st, repo.gates, base2, repo.plan_tree, key2)
    assert verdict["decision"] == "reset" and verdict["reason"] == "outer-registry"
