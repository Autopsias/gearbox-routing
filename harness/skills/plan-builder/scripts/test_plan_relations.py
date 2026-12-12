#!/usr/bin/env python3
"""Optional top-level `target_repos` and `depends_on_plans` validation, self-ref checks, and manifest emission.

Run: PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 scripts/pytest-m -q skills/plan-builder/scripts/test_plan_relations.py

Note for s05 integration (pg-core): once scripts/plan_board/{discover,waves}.py land alongside
plan_relations.py, verify the two-repo duplicate-basename acceptance case end-to-end where two
discovered repos share a basename, one contains the matching CLOSED plan, and a dependent plan
using `<repo>/<slug>` is accepted by plan-builder and stays blocked in waves.py with
`ambiguous_dependency`.
"""

import copy
import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import build_plan as bp  # noqa: E402
import hardening_banner as hb  # noqa: E402
import plan_relations as pr  # noqa: E402

# Public bundles omit the private workspace index. Bare self-references still fail.
STANDALONE = (SCRIPT_DIR.parents[2] / "SYNCED-FROM").is_file() and pr._load_discover() is None

_BASE_SPEC = {
    "title": "Plan relations fixture",
    "created": "2026-11-30",
    "categories": [{"key": "core", "label": "Core"}],
    "items": [
        {
            "id": "it-1",
            "title": "Implement feature",
            "category": "core",
            "human_summary": "Adds the feature.",
            "deliverable": "feature.py",
            "touches": "feature.py",
        }
    ],
    "sessions": [
        {
            "id": "s01",
            "title": "Build feature",
            "model": "Sonnet",
            "effort": "medium",
            "items": ["it-1"],
            "prompt": "Build feature.py and test it.",
            "dispatch": {"subagent_type": None, "depends_on": []},
        }
    ],
    "infographic": {
        "type": "phase-journey",
        "phases": [{"label": "Build", "sessions": ["s01"]}],
    },
}

_LEGACY_MANIFEST_BASELINE = (
    json.dumps(
        {
            "plan_schema_version": 7,
            "title": "Plan relations fixture",
            "created": "2026-11-30",
            "items": [
                {"id": "it-1", "title": "Implement feature", "category": "core", "touches": "feature.py"}
            ],
            "sessions": [
                {
                    "id": "s01",
                    "title": "Build feature",
                    "items": ["it-1"],
                    "model": "Sonnet",
                    "effort": "medium",
                    "reasoning": "",
                    "peer_triggers": [],
                    "task_class": "",
                    "acceptance_review": False,
                    "prompt_file": "sessions/s01.prompt.md",
                    "context_file": "sessions/s01.context.md",
                    "dispatch": {
                        "subagent_type": None,
                        "parallel_group": None,
                        "depends_on": [],
                        "depends_on_policy": "all",
                        "requires_human_checkpoint": False,
                        "checkpoint": None,
                        "checkpoint_policy": None,
                        "guards_irreversible": False,
                        "max_retries": 0,
                        "model_fallbacks": [],
                        "reasoning_fallbacks": [],
                    },
                }
            ],
        },
        indent=2,
        ensure_ascii=False,
    )
    + "\n"
).encode("utf-8")


def _spec(**overrides):
    s = copy.deepcopy(_BASE_SPEC)
    s.update(overrides)
    return s


def _make_git_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    (path / ".git").mkdir(exist_ok=True)
    return path


def _write_config(tmp_path: Path, payload: dict) -> Path:
    cfg = tmp_path / "plan-board-config.json"
    cfg.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return cfg


def test_dependency_reference_forms():
    pr.validate_relations(_spec(depends_on_plans=["auth-v2", "api/auth-v2", "other_repo/plan.1"]))
    pr.validate_relations(_spec(target_repos=["your-private-harness", "profile-a-brain", "api_v2"]))

    bad_deps = [
        "auth-v2",
        True,
        123,
        [],
        [""],
        ["   "],
        [None],
        [True],
        [" auth-v2"],
        ["auth-v2 "],
        ["/auth-v2"],
        ["api/"],
        ["/"],
        ["a/b/c"],
        ["api /auth-v2"],
        ["api/ auth-v2"],
        ["api\n/auth-v2"],
        ["api/\nauth-v2"],
        ["../auth-v2"],
        ["auth-v2", "auth-v2"],
        ["API/auth-v2", "api/auth-v2"],
    ]
    for bad in bad_deps:
        with pytest.raises(ValueError):
            pr.validate_relations(_spec(depends_on_plans=bad))

    bad_repos = ["api", False, [], [""], [" api"], ["api "], ["a/b"], [42], ["api", "API"]]
    for bad in bad_repos:
        with pytest.raises(ValueError):
            pr.validate_relations(_spec(target_repos=bad))


def test_build_manifest_relations_field_presence(tmp_path):
    cases = [
        ("neither", {}, None, None),
        ("repos-only", {"target_repos": ["api", "web"]}, ["api", "web"], None),
        ("deps-only", {"depends_on_plans": ["base-plan", "api/schema-v2"]}, None, ["base-plan", "api/schema-v2"]),
        ("both", {"target_repos": ["api"], "depends_on_plans": ["base-plan"]}, ["api"], ["base-plan"]),
    ]
    for name, extra, exp_repos, exp_deps in cases:
        out_dir = tmp_path / name
        bp.build(_spec(**extra), out_dir)
        raw = (out_dir / "manifest.json").read_bytes()
        manifest = json.loads(raw.decode("utf-8"))
        if name == "neither":
            assert raw == _LEGACY_MANIFEST_BASELINE
        assert manifest.get("target_repos") == exp_repos
        assert manifest.get("depends_on_plans") == exp_deps
        if exp_repos is None:
            assert "target_repos" not in manifest
        if exp_deps is None:
            assert "depends_on_plans" not in manifest


def test_build_rejects_self_dependency_for_custom_output(tmp_path, monkeypatch):
    work_api = _make_git_repo(tmp_path / "work" / "api")
    vendor_api = _make_git_repo(tmp_path / "vendor" / "api")
    other_repo = _make_git_repo(tmp_path / "work" / "other")
    cfg = _write_config(tmp_path, {"roots": [str(work_api), str(other_repo)], "aliases": {"core-api": "api"}})
    monkeypatch.setattr(pr, "DEFAULT_CONFIG_PATH", cfg)

    out_dir = work_api / "_plans" / "custom-plan"

    # Bare, uniquely resolved repo-qualified, and uniquely resolved alias-qualified self-refs all fail
    # before writing any files to disk.
    qualified = () if STANDALONE else ("api/custom-plan", "API/custom-plan", "core-api/custom-plan")
    for self_ref in ("custom-plan", *qualified):
        with pytest.raises(ValueError, match="cannot depend on itself"):
            bp.build(_spec(depends_on_plans=[self_ref]), out_dir)
        assert not out_dir.exists()

    # Different repo with the same slug is accepted.
    bp.build(_spec(depends_on_plans=["other/custom-plan"]), out_dir)
    assert (out_dir / "manifest.json").is_file()

    # Two-api-roots regression: defaults contain only /work/api (rejects api/custom-plan),
    # while explicit roots contain BOTH /work/api and /vendor/api so `api` is ambiguous
    # and plan-builder accepts it for the scheduler to emit `ambiguous_dependency`.
    out_ambig = work_api / "_plans" / "custom-plan-ambig"
    if not STANDALONE:
        with pytest.raises(ValueError, match="cannot depend on itself"):
            bp.build(_spec(depends_on_plans=["api/custom-plan-ambig"]), out_ambig)
    bp.build(
        _spec(depends_on_plans=["api/custom-plan-ambig"]),
        out_ambig,
        roots=[str(work_api), str(vendor_api)],
    )
    assert json.loads((out_ambig / "manifest.json").read_text(encoding="utf-8"))["depends_on_plans"] == [
        "api/custom-plan-ambig"
    ]


def test_cli_roots_accepts_ambiguous_self_named_repo(tmp_path):
    work_api = _make_git_repo(tmp_path / "work" / "api")
    vendor_api = _make_git_repo(tmp_path / "vendor" / "api")
    plan_dir = work_api / "_plans" / "custom-plan"
    plan_dir.mkdir(parents=True)
    spec_path = plan_dir / "spec.json"
    dep = "custom-plan" if STANDALONE else "api/custom-plan"
    spec_path.write_text(json.dumps(_spec(depends_on_plans=[dep]), indent=2) + "\n", encoding="utf-8")

    # Single root: rejected as uniquely resolved self-dependency.
    bad = subprocess.run(
        [sys.executable, str(SCRIPT_DIR / "build_plan.py"), str(spec_path), str(plan_dir), "--roots", str(work_api)],
        capture_output=True,
        text=True,
    )
    assert bad.returncode != 0
    assert "cannot depend on itself" in bad.stderr

    # Both api roots via --roots: ambiguous repo accepted by builder for scheduler diagnostic.
    if STANDALONE:
        spec_path.write_text(json.dumps(_spec(depends_on_plans=["api/custom-plan"])))
    ok = subprocess.run(
        [
            sys.executable,
            str(SCRIPT_DIR / "build_plan.py"),
            str(spec_path),
            str(plan_dir),
            "--rebuild",
            "--roots",
            str(work_api),
            str(vendor_api),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert ok.returncode == 0
    assert (plan_dir / "manifest.json").is_file()


def test_rejected_cli_rebuild_with_stamp_hardening_preserves_files_byte_identically(tmp_path):
    work_api = _make_git_repo(tmp_path / "work" / "api")
    plan_dir = work_api / "_plans" / "custom-plan"
    bp.build(_spec(), plan_dir)

    # Inject a self-dependency into spec.json after initial build.
    spec_path = plan_dir / "spec.json"
    mutated = json.loads(spec_path.read_text(encoding="utf-8"))
    mutated["depends_on_plans"] = ["custom-plan" if STANDALONE else "api/custom-plan"]
    spec_path.write_text(json.dumps(mutated, indent=2) + "\n", encoding="utf-8")

    tracked = ("spec.json", "PLAN.html", "manifest.json", "run_state.json")
    before = {name: (plan_dir / name).read_bytes() for name in tracked}
    stamp = json.dumps(
        {"timestamp": "2026-11-30T12:00:00Z", "blockers_remaining": 0, "recommend_exit_now": True}
    )

    res = subprocess.run(
        [
            sys.executable,
            str(SCRIPT_DIR / "build_plan.py"),
            str(spec_path),
            str(plan_dir),
            "--rebuild",
            "--roots",
            str(work_api),
            "--stamp-hardening",
            stamp,
        ],
        capture_output=True,
        text=True,
    )
    assert res.returncode != 0
    assert "cannot depend on itself" in res.stderr
    for name in tracked:
        assert (plan_dir / name).read_bytes() == before[name], f"{name} was mutated on rejected rebuild"


def test_editing_relations_updates_spec_sha256():
    base = _spec()
    with_repos = _spec(target_repos=["api"])
    with_deps = _spec(depends_on_plans=["other-plan"])
    assert hb.compute_spec_hash(base) != hb.compute_spec_hash(with_repos)
    assert hb.compute_spec_hash(base) != hb.compute_spec_hash(with_deps)
    assert hb.compute_spec_hash(with_repos) != hb.compute_spec_hash(with_deps)
