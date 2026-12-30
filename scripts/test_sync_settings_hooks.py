"""REP-03: settings.json ships only hook entries whose files ship."""
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "sync_from_claude", Path(__file__).with_name("sync-from-claude.py")
)
assert _spec and _spec.loader
sync = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sync)


def _cmd(command, matcher=None):
    group = {"hooks": [{"type": "command", "command": command}]}
    if matcher:
        group["matcher"] = matcher
    return group


def _harness(tmp_path, hooks, files=("hooks/shipped.sh",)):
    harness = tmp_path / "harness"
    for rel in files:
        (harness / rel).parent.mkdir(parents=True, exist_ok=True)
        (harness / rel).write_text("#!/bin/sh\n")
    (harness / "settings.json").write_text(json.dumps({"hooks": hooks}))
    return harness


def _load(harness):
    return json.loads((harness / "settings.json").read_text())["hooks"]


def test_hook_on_missing_file_is_dropped_with_its_empty_group_and_event(tmp_path):
    harness = _harness(tmp_path, {
        "Stop": [_cmd('p="$HOME/.claude/hooks/private.py"; exec python3 "$p"')],
        "PreToolUse": [_cmd("~/.claude/scripts/private.sh", "Bash")],
    })
    dropped = sync.prune_settings_hooks(harness)
    assert len(dropped) == 2
    assert _load(harness) == {}


def test_hook_on_exported_file_is_kept(tmp_path):
    keep = _cmd('p="$HOME/.claude/hooks/shipped.sh"; [ -f "$p" ] || exit 0; exec bash "$p"')
    harness = _harness(tmp_path, {"Stop": [keep, _cmd("~/.claude/hooks/gone.sh")]})
    dropped = sync.prune_settings_hooks(harness)
    assert dropped == ["Stop: ~/.claude/hooks/gone.sh (names a file not in the export: hooks/gone.sh)"]
    assert _load(harness) == {"Stop": [keep]}
    assert sync.check_settings_hooks(tmp_path) == []


def test_unparseable_reference_is_dropped(tmp_path):
    harness = _harness(tmp_path, {"Stop": [
        _cmd('"$CLAUDE_PROJECT_DIR"/.claude/hooks/shipped.sh'),
        _cmd("~/.claude/hooks/$NAME.sh"),
        _cmd("~/.claude/hooks/../hooks/shipped.sh"),
    ]})
    dropped = sync.prune_settings_hooks(harness)
    assert len(dropped) == 3 and all("unparseable" in d for d in dropped)
    assert _load(harness) == {}


def test_manifest_exclude_unwires_a_shipped_hook(tmp_path):
    harness = _harness(tmp_path, {"Stop": [_cmd("~/.claude/hooks/shipped.sh")]})
    exclude = sync.settings_hook_exclude({"settings_hook_exclude": ["hooks/shipped.sh"]})
    dropped = sync.prune_settings_hooks(harness, exclude)
    assert "settings_hook_exclude" in dropped[0]
    assert _load(harness) == {}
    assert sync.settings_hook_exclude({}) == frozenset()


def test_scan_goes_red_on_a_planted_dangling_hook(tmp_path):
    _harness(tmp_path, {"Stop": [_cmd("~/.claude/hooks/shipped.sh")]})
    assert sync.check_settings_hooks(tmp_path) == []
    _harness(tmp_path, {"Stop": [_cmd("~/.claude/hooks/shipped.sh"), _cmd("~/.claude/hooks/planted.py")]})
    hits = sync.check_settings_hooks(tmp_path)
    assert len(hits) == 1 and "planted.py" in hits[0]
    # ... and the hit reaches the scan layer's verdict, not just the helper.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True, env=env)
    green, output, count = sync.run_blocked_pattern_scan(tmp_path, ["never-matches-anything-xyz"])
    assert not green and "planted.py" in output


def test_public_policy_is_mirrored_with_task_tokens(tmp_path):
    repo = Path(__file__).resolve().parents[1]
    harness = tmp_path / "harness"
    assert sync.mirror_public_files(repo, harness) == ["model-routing.yaml"]
    text = (harness / "model-routing.yaml").read_text()
    for line in ("      cheap_fast:        haiku ", "      workhorse:         sonnet ",
                 "      frontier_reasoner: opus ", "      apex_model: fable ",
                 "      frontier_reasoner: glm-5.3".replace("glm-5.3", "opus")):
        assert line in text, line
    openai = (repo / "claude" / "model-routing.yaml").read_text().split("\n  openai:\n", 1)[1]
    workhorse = re.search(r"^      workhorse:\s+(\S+)", openai, re.M)
    assert workhorse and workhorse.group(1) in text   # other profiles keep vendor ids
    assert "  claude-haiku-5-5:" in text             # so does the price table


def test_the_exported_runner_can_climb_the_mirrored_policy(tmp_path):
    """plan-execute walks the ladder from Task tokens; with vendor ids it found nothing."""
    repo = Path(__file__).resolve().parents[1]
    sync.mirror_public_files(repo, tmp_path)
    spec = importlib.util.spec_from_file_location("rr", repo / "harness" / "scripts" / "resolve_route.py")
    rr = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rr)
    nxt = rr.escalate("agentic_build", "anthropic", current={"model_id": "sonnet", "native_effort": "high"},
                      ssot_path=str(tmp_path / "model-routing.yaml"))
    assert nxt != rr.EXHAUSTED and nxt["model_id"] in ("sonnet", "opus"), nxt


def test_the_exported_runner_finds_a_google_profile_that_agy_accepts(tmp_path):
    """plan-execute asks for provider `google`; `agy` has no Flash-Lite and no `minimal` effort."""
    repo = Path(__file__).resolve().parents[1]
    sync.mirror_public_files(repo, tmp_path)
    spec = importlib.util.spec_from_file_location("rr", repo / "harness" / "scripts" / "resolve_route.py")
    rr = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rr)
    for task_class in ("mechanical", "standard_build", "agentic_build", "deep_reasoning", "linchpin"):
        cell = rr.resolve(task_class, "google", ssot_path=str(tmp_path / "model-routing.yaml"))
        assert "flash-lite" not in cell["model_id"] and cell["native_effort"] in ("low", "medium", "high"), cell


def test_task_token_rewrite_fails_closed_on_an_unknown_id():
    import pytest

    for provider, model in (("anthropic", "mystery-model"), ("zai", "glm-5.3-flashx"), ("zai", "glm-mystery")):
        bad = f"providers:\n  {provider}:\n    models:\n      cheap_fast: {model}\n"
        with pytest.raises(sync.SyncError):
            sync.to_task_tokens(bad)


def test_mirror_fails_closed_when_the_public_policy_is_missing(tmp_path):
    import pytest

    with pytest.raises(sync.SyncError):
        sync.mirror_public_files(tmp_path, tmp_path / "harness")


def test_a_missing_source_stops_the_copy_before_anything_is_written(tmp_path):
    source = tmp_path / "src"
    (source / "skills" / "good").mkdir(parents=True)
    (source / "skills" / "good" / "SKILL.md").write_text("ok\n")
    harness = tmp_path / "harness"
    harness.mkdir()
    manifest = {"entries": [
        {"path": "skills/good/", "verdict": "publish"},
        {"path": "skills/gone/ (symlink -> ~/.agents/skills/gone/)", "verdict": "publish"},
    ]}
    try:
        sync.copy_entries(manifest, source, harness, [])
    except sync.SyncError as e:
        assert "nothing copied" in str(e) and "skills/gone" in str(e)
    else:
        raise AssertionError("a missing source must stop the copy")
    assert list(harness.iterdir()) == []



_ROOT = Path(__file__).resolve().parents[1]


def test_mirrored_consumers_name_deployed_paths_and_leave_the_source_alone(tmp_path):
    source = _ROOT / "claude" / "model-routing.yaml"
    before = source.read_bytes()
    sync.mirror_public_files(_ROOT, tmp_path)
    block = (tmp_path / "model-routing.yaml").read_text().split("\nconsumers:\n", 1)[1]
    keys = re.findall(r"^  (\S+):\s+\{", block, re.M)
    assert {"skills/routing-update/", "skills/routing-retro/", "scripts/resolve_route.py"} <= set(keys)
    assert not [k for k in keys if k.startswith("claude/")]
    assert source.read_bytes() == before


def test_consumer_rewrite_fails_closed_on_an_unmapped_claude_path():
    with pytest.raises(sync.SyncError):
        sync.to_deployed_consumer_paths("a: 1\nconsumers:\n  claude/other.md: { stamp: x }\n")


def test_exported_digest_command_runs_in_a_scratch_install(tmp_path):
    template = sync._scrub_claude_md((_ROOT / "harness" / "CLAUDE.md.template").read_text(encoding="utf-8"))
    assert not re.search(r"(?<![\w./])claude/(?:scripts|model-routing)", template)
    [command] = re.findall(r"^    (python3 .*render-routing-digest\.py.*)$", template, re.M)

    env = {**os.environ, "HOME": str(tmp_path), "PYTHONDONTWRITEBYTECODE": "1"}
    env.pop("CLAUDE_HOME", None)
    home = tmp_path / ".claude"
    install = subprocess.run(
        ["bash", str(_ROOT / "install.sh"), "--target-home", str(home),
         "--i-understand-this-mutates-live-home", "--accept-example-profile"],
        capture_output=True, text=True, env=env, cwd=tmp_path)
    assert install.returncode == 0, install.stdout + install.stderr
    (home / "CLAUDE.md").write_text(template, encoding="utf-8")  # the adopter's rules file

    run = subprocess.run(["sh", "-c", command], capture_output=True, text=True, env=env, cwd=tmp_path)
    assert run.returncode == 0, run.stdout + run.stderr
    assert "deliberately not exported" not in (home / "CLAUDE.md").read_text(encoding="utf-8")


def test_pre_push_scan_only_invocation_still_works(tmp_path):
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    for name in ("sync-from-claude.py", "sync_scrub.py", "sync_scan.py"):
        shutil.copy(_ROOT / "scripts" / name, repo / "scripts")
    shutil.copy(_ROOT / ".gitleaks.toml", repo)
    (repo / ".gitignore").write_text("__pycache__/\n", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "PYTHONDONTWRITE"))}
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
           "-c", "core.hooksPath=/dev/null"]
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "base"]):
        subprocess.run([*git, *args], check=True, env=env)
    head = subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True,
                          env=env).stdout.strip()
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"_meta": {"schema_version": "2"}, "entries": [{}],
                                    "blocked_patterns": ["never-matches-anything-xyz"]}))
    argv = [sys.executable, "scripts/sync-from-claude.py", "--scan-only", "--scan-push-input",
            "--push-remote", "origin", "--manifest", str(manifest)]
    verdict = "GREEN"
    if not shutil.which("gitleaks"):
        argv.append("--allow-missing-scanner")  # CI runs the unit tests without a scanner
        verdict = "GREEN" if shutil.which("semgrep") else "INCOMPLETE"
    proc = subprocess.run(argv, input=f"refs/heads/x {head} refs/heads/x {'0' * 40}\n",
                          capture_output=True, text=True, cwd=repo, env=env)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "scanned 1 outgoing commit(s)" in proc.stdout and f"OVERALL: {verdict}" in proc.stdout
    assert not (tmp_path / "gearbox-export-provenance.jsonl").exists()
