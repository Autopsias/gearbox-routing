"""sensitive_paths: a change touching a sensitive path raises the review level."""
import json
import subprocess

import sensitive_paths as sp


def test_hooks_hit_swaps_low_for_medium_and_adds_adversarial():
    out = sp.raise_gates(["hooks/dispatch-audit.py"], ["code-review-gate", "llm-review-low"])
    assert out == ["code-review-gate", "llm-review-medium", "adversarial-review"]


def test_cross_family_low_hit_swaps_to_medium():
    out = sp.raise_gates([".github/workflows/verify.yml"], ["cross-family-review-low"])
    assert out == ["cross-family-review-medium", "adversarial-review"]


def test_canary_ids_swap_to_their_medium_canary():
    out = sp.raise_gates(["settings.json"], ["llm-review-low-canary"])
    assert out == ["llm-review-medium-canary", "adversarial-review"]


def test_every_listed_path_is_a_hit():
    for p in ("hooks/a/b.py", "settings.json", "githooks/pre-commit",
              "scripts/gearbox", "scripts/gearbox_deploy.py", "model-routing.yaml",
              ".github/workflows/ci.yml", ".claude/sensitive-paths.txt"):
        assert sp.hits([p]) == [p], p


def test_path_outside_the_list_leaves_ids_unchanged():
    ids = ["code-review-gate", "llm-review-low"]
    assert sp.raise_gates(["skills/foo/hooks/x.py", "skills/foo/settings.json"], ids) == ids


def test_empty_path_list_leaves_ids_unchanged():
    ids = ["llm-review-low"]
    assert sp.raise_gates([], ids) == ids
    assert sp.raise_gates(["hooks/x.py"], ids, patterns=()) == ids


def test_unreadable_paths_fail_closed():
    """None = the file set could not be read: raised, never left at low."""
    assert sp.raise_gates(None, ["llm-review-low"]) == ["llm-review-medium", "adversarial-review"]


def test_effective_verify_unreadable_paths_synthesize_the_block(monkeypatch):
    monkeypatch.setattr(sp, "session_paths", lambda *_: None)
    assert sp.effective_verify("p", "s01", None) == {"gates": ["adversarial-review"],
                                                     "max_rework": 1}


def test_effective_verify_empty_paths_leave_vb_alone(tmp_path, monkeypatch):
    monkeypatch.setattr(sp, "session_paths", lambda *_: [])
    assert sp.effective_verify(str(tmp_path), "s01", None) is None


def test_no_duplicate_ids():
    out = sp.raise_gates(["hooks/x.py"],
                         ["llm-review-low", "llm-review-medium", "adversarial-review"])
    assert out == ["llm-review-medium", "adversarial-review"]


def test_session_already_at_medium_only_gains_adversarial():
    ids = ["code-review-gate", "llm-review-medium", "cross-family-review-medium"]
    assert sp.raise_gates(["hooks/x.py"], ids) == ids + ["adversarial-review"]


def _git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def test_compute_gates_raises_a_session_whose_change_hits_hooks(tmp_path, monkeypatch):
    """End to end through verify.compute_gates: the real file set of a real tree."""
    import verify
    root = tmp_path / "repo"
    (root / "hooks").mkdir(parents=True)
    _git(root, "init", "-q")
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q",
         "--allow-empty", "-m", "base")
    # A project-local entry still wins over the bundled default.
    (root / ".claude").mkdir()
    (root / ".claude" / "eval-gates.json").write_text(json.dumps(
        {"adversarial-review": {"kind": "skill", "skill": "adversarial-review"}}))
    plan = root / "_plans" / "p"
    plan.mkdir(parents=True)
    manifest = {"sessions": [{"id": "s01", "verify": {"gates": ["llm-review-low"]}}]}
    (plan / "manifest.json").write_text(json.dumps(manifest))
    monkeypatch.chdir(root)

    def names():
        return [g["name"] for g in verify.compute_gates(str(plan), manifest, "s01")]

    assert names() == ["gate:llm-review-low"]
    (root / "hooks" / "new.py").write_text("x = 1\n")
    assert names() == ["gate:llm-review-medium", "gate:adversarial-review"]


def test_workflow_change_resolves_every_gate_against_the_bundled_default(tmp_path, monkeypatch):
    """Regression (example-site s06b): a repo with NO .claude/eval-gates.json
    and a session touching .github/workflows/* must resolve every raised gate,
    including adversarial-review, from eval-gates.default.json alone."""
    import verify
    root = tmp_path / "repo"
    (root / ".github" / "workflows").mkdir(parents=True)
    _git(root, "init", "-q")
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q",
         "--allow-empty", "-m", "base")
    plan = root / "_plans" / "p"
    plan.mkdir(parents=True)
    manifest = {"sessions": [{"id": "s01", "verify": {"gates": ["llm-review-low"]}},
                             {"id": "s02"}]}
    (plan / "manifest.json").write_text(json.dumps(manifest))
    monkeypatch.chdir(root)
    (root / ".github" / "workflows" / "ci.yml").write_text("on: push\n")
    assert not (root / ".claude" / "eval-gates.json").exists()

    def names(sid):
        return [g["name"] for g in verify.compute_gates(str(plan), manifest, sid)]

    assert names("s01") == ["gate:llm-review-medium", "gate:adversarial-review"]
    assert names("s02") == ["gate:adversarial-review"]


def _no_verify_plan(tmp_path, monkeypatch):
    """A real git tree whose plan has one session with NO verify block."""
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q",
         "--allow-empty", "-m", "base")
    (root / ".claude").mkdir()
    (root / ".claude" / "eval-gates.json").write_text(json.dumps(
        {"adversarial-review": {"kind": "skill", "skill": "adversarial-review"}}))
    plan = root / "_plans" / "p"
    plan.mkdir(parents=True)
    manifest = {"sessions": [{"id": "s01"}]}
    (plan / "manifest.json").write_text(json.dumps(manifest))
    monkeypatch.chdir(root)
    return root, plan, manifest


def test_no_verify_session_hitting_hooks_gets_adversarial_review(tmp_path, monkeypatch):
    import verify
    root, plan, manifest = _no_verify_plan(tmp_path, monkeypatch)
    (root / "hooks").mkdir()
    (root / "hooks" / "new.py").write_text("x = 1\n")
    gates = verify.compute_gates(str(plan), manifest, "s01")
    assert [g["name"] for g in gates] == ["gate:adversarial-review"]


def test_no_verify_session_outside_the_list_gets_no_gates(tmp_path, monkeypatch):
    import verify
    root, plan, manifest = _no_verify_plan(tmp_path, monkeypatch)
    (root / "skills" / "foo").mkdir(parents=True)
    (root / "skills" / "foo" / "x.py").write_text("x = 1\n")
    assert verify.compute_gates(str(plan), manifest, "s01") == []


def test_apply_marks_a_no_verify_sensitive_session_verify_pending(tmp_path, capsys, monkeypatch):
    """Through run.cmd_apply: without the synthesized block the session would go
    straight to DONE and never enter the verify sub-loop."""
    import run
    from test_verify import SESS, _begin_doing, _status, make_plan
    plan_dir = make_plan(tmp_path, [SESS])
    _begin_doing(plan_dir, "s01")
    out_file = tmp_path / "co.txt"
    out_file.write_text(
        '<plan-execute-closeout>\n'
        '{"session":"s01","result":"DONE","items_completed":["it-1"],'
        '"items_blocked":[],"notes":{},"dispatch_next":true,'
        '"human_checkpoint_reason":null}\n'
        '</plan-execute-closeout>')
    monkeypatch.setattr(sp, "session_paths", lambda *_: ["hooks/x.py"])
    run.cmd_apply(str(plan_dir), "s01", str(out_file))
    printed = json.loads(capsys.readouterr().out)
    assert printed["verify_pending"] is True
    assert printed["verify"] == {"gates": ["adversarial-review"], "max_rework": 1}
    assert _status(plan_dir, "s01") == "DOING"


def test_git_tree_whose_file_set_fails_raises_through_compute_gates(tmp_path, monkeypatch):
    """Codex rework-2 finding: a valid worktree where changed_files returns None
    must fail closed, not fall through at the low level."""
    import gate_files
    import verify
    root, plan, manifest = _no_verify_plan(tmp_path, monkeypatch)
    manifest["sessions"][0]["verify"] = {"gates": ["llm-review-low"]}
    monkeypatch.setattr(gate_files, "changed_files", lambda *_a, **_k: None)
    assert sp.session_paths(str(plan), "s01") is None
    names = [g["name"] for g in verify.compute_gates(str(plan), manifest, "s01")]
    assert names == ["gate:llm-review-medium", "gate:adversarial-review"]


def test_tree_with_no_git_reads_as_empty(tmp_path, monkeypatch):
    import verify
    plan = tmp_path / "_plans" / "p"
    plan.mkdir(parents=True)
    manifest = {"sessions": [{"id": "s01"}]}
    (plan / "manifest.json").write_text(json.dumps(manifest))
    monkeypatch.chdir(tmp_path)
    assert sp.session_paths(str(plan), "s01") == []
    assert verify.compute_gates(str(plan), manifest, "s01") == []


def test_load_patterns_absent_file_preserves_sensitive(tmp_path, monkeypatch):
    root, plan, _ = _no_verify_plan(tmp_path, monkeypatch)
    assert sp.load_patterns(None) == sp.SENSITIVE
    assert sp.load_patterns(str(plan)) == sp.SENSITIVE
    # Even when .claude itself is absent, confirmed absence returns SENSITIVE.
    (root / ".claude" / "eval-gates.json").unlink()
    (root / ".claude").rmdir()
    assert sp.load_patterns(str(plan)) == sp.SENSITIVE


def test_repo_sensitive_paths_merges_additively_and_normalizes(tmp_path, monkeypatch):
    root, plan, _ = _no_verify_plan(tmp_path, monkeypatch)
    (root / ".claude" / "sensitive-paths.txt").write_text(
        "\n  # auth and migrations\n"
        "/apps/api/auth/*\n"
        "alembic/versions/\n"
        "  billing/*.py  \n"
        "settings.json\n"
    )
    pats = sp.load_patterns(str(plan))
    assert pats is not None
    assert pats[:len(sp.SENSITIVE)] == sp.SENSITIVE
    assert "apps/api/auth/*" in pats
    assert "alembic/versions/*" in pats
    assert "billing/*.py" in pats
    assert pats.count("settings.json") == 1

    # Triggers raise_gates and effective_verify on repo patterns AND built-ins (incl. self-mod).
    for p in ("apps/api/auth/login.py", "alembic/versions/001.py",
              "hooks/x.py", ".claude/sensitive-paths.txt"):
        assert sp.raise_gates([p], ["llm-review-low"], plan_dir=str(plan)) == [
            "llm-review-medium", "adversarial-review"]
    (root / "alembic" / "versions").mkdir(parents=True)
    (root / "alembic" / "versions" / "001_init.py").write_text("pass\n")
    assert sp.effective_verify(str(plan), "s01", None) == {
        "gates": ["adversarial-review"], "max_rework": 1}


def test_compute_gates_raises_on_repo_sensitive_paths_file(tmp_path, monkeypatch):
    import verify
    root, plan, manifest = _no_verify_plan(tmp_path, monkeypatch)
    manifest["sessions"][0]["verify"] = {"gates": ["llm-review-low"]}
    (plan / "manifest.json").write_text(json.dumps(manifest))
    (root / ".claude" / "sensitive-paths.txt").write_text("billing/*\n")
    _git(root, "add", ".claude/sensitive-paths.txt", ".claude/eval-gates.json")
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "policy")

    def names():
        return [g["name"] for g in verify.compute_gates(str(plan), manifest, "s01")]

    assert names() == ["gate:llm-review-low"]
    (root / "billing").mkdir()
    (root / "billing" / "charge.py").write_text("x = 1\n")
    assert names() == ["gate:llm-review-medium", "gate:adversarial-review"]


def test_compute_gates_escalates_sensitive_paths_outside_review_scope(tmp_path, monkeypatch):
    import llm_review_surface as surf
    import review_context as rvs
    import verify
    root, plan, manifest = _no_verify_plan(tmp_path, monkeypatch)
    manifest["sessions"][0] = {
        "id": "s01",
        "review_scope": ["apps/web"],
        "verify": {"gates": ["llm-review-low"]},
    }
    (plan / "manifest.json").write_text(json.dumps(manifest))
    (root / ".claude" / "sensitive-paths.txt").write_text("apps/api/auth/*\n")
    _git(root, "add", ".claude/sensitive-paths.txt", ".claude/eval-gates.json")
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "policy")

    (root / "apps" / "web").mkdir(parents=True)
    (root / "apps" / "web" / "page.tsx").write_text("export const x = 1;\n")
    (root / "apps" / "api" / "auth").mkdir(parents=True)
    (root / "apps" / "api" / "auth" / "login.py").write_text("def login(): pass\n")

    names = [g["name"] for g in verify.compute_gates(str(plan), manifest, "s01")]
    assert names == ["gate:llm-review-medium", "gate:adversarial-review"]
    env = rvs.gate_env(str(plan), "s01", str(root))
    scope = surf.parse_scope(env.get(rvs.SCOPE_ENV, ""))
    assert surf.in_scope("apps/api/auth/login.py", scope)
    assert surf.in_scope("apps/web/page.tsx", scope)


def test_compute_gates_escalates_on_policy_resolution_failure(tmp_path, monkeypatch):
    import os
    import verify
    import worktree as wt

    def _setup(name):
        sub = tmp_path / name
        sub.mkdir()
        root, plan, manifest = _no_verify_plan(sub, monkeypatch)
        manifest["sessions"][0]["verify"] = {"gates": ["llm-review-low"]}
        (plan / "manifest.json").write_text(json.dumps(manifest))
        return root, plan, manifest

    def _assert_closed(plan, manifest):
        assert sp.load_patterns(str(plan)) is None
        names = [g["name"] for g in verify.compute_gates(str(plan), manifest, "s01")]
        assert names == ["gate:llm-review-medium", "gate:adversarial-review"]

    # 1. Unsupported '!' negation syntax
    root, plan, manifest = _setup("negation")
    (root / ".claude" / "sensitive-paths.txt").write_text("!hooks/safe.py\n")
    _assert_closed(plan, manifest)

    # 2. Broken parent .claude symlink (gate resolution uses bundled registry when .claude breaks)
    root, plan, manifest = _setup("broken_symlink")
    (root / ".claude" / "eval-gates.json").unlink()
    (root / ".claude").rmdir()
    os.symlink(root / "does-not-exist", root / ".claude")
    assert sp.load_patterns(str(plan)) is None
    assert sp.raise_gates([], ["llm-review-low"], plan_dir=str(plan)) == [
        "llm-review-medium", "adversarial-review"]

    # 3. chmod 0o000 .claude directory
    root, plan, manifest = _setup("chmod_dir")
    claude_dir = root / ".claude"
    os.chmod(claude_dir, 0o000)
    try:
        assert sp.load_patterns(str(plan)) is None
        assert sp.raise_gates([], ["llm-review-low"], plan_dir=str(plan)) == [
            "llm-review-medium", "adversarial-review"]
    finally:
        os.chmod(claude_dir, 0o755)

    # 4. Unreadable sensitive-paths.txt
    root, plan, manifest = _setup("unreadable_file")
    pol = root / ".claude" / "sensitive-paths.txt"
    pol.write_text("billing/*\n")
    os.chmod(pol, 0o000)
    try:
        _assert_closed(plan, manifest)
    finally:
        os.chmod(pol, 0o644)

    # 5. Git timeout/error inside a git repo
    root, plan, manifest = _setup("git_error")

    def _timeout(_p):
        raise subprocess.TimeoutExpired(["git"], 1)

    monkeypatch.setattr(wt, "repo_root", _timeout)
    assert sp.load_patterns(str(plan)) is None
    assert sp.raise_gates([], ["llm-review-low"], plan_dir=str(plan)) == [
        "llm-review-medium", "adversarial-review"]
    monkeypatch.setattr(wt, "repo_root", lambda _p: None)
    _assert_closed(plan, manifest)


def test_valid_claude_dir_symlink_without_policy_fails_closed(tmp_path, monkeypatch):
    """By design, os.lstat requires a real .claude dir to prove absence (no symlinks)."""
    import os
    import verify
    root, plan, manifest = _no_verify_plan(tmp_path, monkeypatch)
    manifest["sessions"][0]["verify"] = {"gates": ["llm-review-low"]}
    (plan / "manifest.json").write_text(json.dumps(manifest))
    real_claude = root / "real-claude"
    (root / ".claude").rename(real_claude)
    os.symlink(real_claude, root / ".claude")
    assert not (real_claude / "sensitive-paths.txt").exists()
    assert sp.load_patterns(str(plan)) is None
    names = [g["name"] for g in verify.compute_gates(str(plan), manifest, "s01")]
    assert names == ["gate:llm-review-medium", "gate:adversarial-review"]


def test_explicit_patterns_none_fails_closed_and_empty_skips_load(monkeypatch):
    called = []
    monkeypatch.setattr(sp, "load_patterns", lambda _p=None: called.append(1) or sp.SENSITIVE)
    assert sp.raise_gates([], ["llm-review-low"], patterns=None) == [
        "llm-review-medium", "adversarial-review"]
    assert sp.raise_gates(["hooks/x.py"], ["llm-review-low"], patterns=(), plan_dir="ignored") == [
        "llm-review-low"]
    assert called == []
