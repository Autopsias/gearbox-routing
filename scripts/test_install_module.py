"""install-module: every module card installs cleanly into a scratch home.

These tests run the real card blocks, so a card that names a missing file, or
installs a script without the modules it imports, fails here instead of on a
reader's machine.
"""
import ast
import functools
import importlib.machinery
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
loader = importlib.machinery.SourceFileLoader("install_module", str(ROOT / "install-module"))
spec = importlib.util.spec_from_loader("install_module", loader)
assert spec
im = importlib.util.module_from_spec(spec)
loader.exec_module(im)

MODULES = sorted(p.stem for p in im.CARDS.glob("*.md") if p.stem not in im.NOT_MODULES)


@pytest.mark.parametrize("name", MODULES)
@pytest.mark.parametrize("with_optional", [False, True])
def test_card_installs_and_its_python_finds_its_imports(name, with_optional, tmp_path):
    home = tmp_path / "claude"
    im.install(name, home, dry=False, with_optional=with_optional)
    missing = []
    for f in home.rglob("*.py"):
        try:
            tree = ast.parse(f.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError):
            continue
        for n in ast.walk(tree):
            mods = ([a.name for a in n.names] if isinstance(n, ast.Import)
                    else [n.module] if isinstance(n, ast.ImportFrom) and n.module and n.level == 0 else [])
            for mod in mods:
                rel = f.parent.relative_to(home) / (mod.split(".")[0] + ".py")
                if (ROOT / "harness" / rel).exists() and not (home / rel).exists():
                    missing.append(f"{f.relative_to(home)} imports {rel}")
    assert not missing, f"{name}: the card does not install a module its files import:\n" + "\n".join(sorted(set(missing)))


@pytest.mark.parametrize("name", MODULES)
def test_install_twice_then_remove_leaves_settings_as_before(name, tmp_path):
    home = tmp_path / "claude"
    home.mkdir()
    before = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "mine"}]}]},
              "model": "opus"}
    (home / "settings.json").write_text(json.dumps(before))
    im.install(name, home, dry=False, with_optional=True)
    once = json.loads((home / "settings.json").read_text())
    im.install(name, home, dry=False, with_optional=True)
    assert json.loads((home / "settings.json").read_text()) == once, "a second install changed settings.json"
    im.remove(name, home, dry=False)
    assert json.loads((home / "settings.json").read_text()) == before


@pytest.mark.parametrize("with_optional", [False, True])
def test_portable_workflows_run_from_installed_files(tmp_path, with_optional):
    home = tmp_path / ".claude"
    for module in ("general-commands", "skill-authoring", "investigation", "govrun"):
        im.install(module, home, dry=False, with_optional=with_optional)
    env = {**os.environ, "HOME": str(tmp_path), "CODEX_HOME": str(tmp_path / ".codex")}
    assert (home / "skills/codex-skill-sync/scripts/sync_from_claude.py").is_file() == with_optional
    assert (home / "scripts/ontology_cli.py").is_file() == with_optional
    scripts = ["merge_when_green.py", "govrun.py"]
    if with_optional:
        scripts.append("ontology_cli.py")
    for script in scripts:
        help_text = subprocess.check_output([sys.executable, home / "scripts" / script, "--help"],
                                            cwd=tmp_path, env=env, text=True)
        assert "usage:" in help_text
    harness = ROOT / "harness"
    ports = tmp_path / ".codex/skills"
    subprocess.run([sys.executable, harness / "scripts/gearbox-codex.py", "render",
                    "--claude-dir", harness, "--pathspec", harness / "scripts/deploy.pathspec",
                    "--codex-skills", ports], env=env, check=True, capture_output=True)
    assert (ports / "improve-harness/SKILL.md").read_bytes() == (
        harness / "skills/improve-harness/codex/SKILL.md").read_bytes()
    assert (home / "skills/improve/SKILL.md").is_file()
    assert (home / "scripts/codex_parity.py").is_file()
    assert (home / "scripts/improve_ledger.py").is_file()


@pytest.mark.parametrize("with_optional", [False, True])
def test_installed_routing_report_reads_a_turn(tmp_path, with_optional):
    home = tmp_path / ".claude"
    im.install("routing-skills", home, dry=False, with_optional=with_optional)
    ledger = tmp_path / "turns.ndjson"
    turn = dict(ts="2026-11-30T10:00:00Z", session="sample", turn=1, task_type="quick",
                model="claude-haiku-5-5", effort="high", pushback_count=0, effort_source="stop",
                entrypoint="cli", nudge_shown=False, would_nudge=False)
    ledger.write_text(json.dumps(turn) + "\n")
    script = home / "skills/routing-retro/scripts/main_session_turns.py"
    cmd = [sys.executable, script, "--ledger", ledger, "--now", "2026-12-01T12:00:00Z"]
    env = {**os.environ, "HOME": str(tmp_path)}
    report = json.loads(subprocess.check_output(cmd, cwd=tmp_path, env=env))
    # A missing advice table produces a JSON error even when the process exits zero.
    assert "error" not in report, report
    assert report["health"]["lines"] == 1 and report["malformed"] == 0

    missing = json.loads(subprocess.check_output(
        [*cmd, "--table", tmp_path / "absent.json"], cwd=tmp_path, env=env))
    assert "advice table" in missing["error"] and missing["display_verdict"] == "broken"


def test_installed_pipeline_reads_a_new_plan(tmp_path):
    """The pipeline loads some files by path. The import check above cannot see a missing one."""
    home, repo = tmp_path / ".claude", tmp_path / "code/shop"
    for module in ("plan-pipeline", "plans-tidy"):
        im.install(module, home, dry=False, with_optional=False)
    skills, env = home / "skills", {**os.environ, "HOME": str(tmp_path)}
    spec = json.loads((skills / "plan-builder/scripts/fixtures/sample-spec.json").read_text())
    for s in spec["sessions"]:
        if s["dispatch"].get("requires_human_checkpoint"):
            s["dispatch"]["checkpoint"] = {"reason": "Customers see the new price.", "decision": "Switch it on?"}
    (tmp_path / "spec.json").write_text(json.dumps(spec))
    subprocess.run(["git", "init", "-q", repo], env=env, check=True)

    def run(script, *args):
        r = subprocess.run([sys.executable, skills / script, *args], cwd=repo, env=env, capture_output=True, text=True)
        assert r.returncode == 0, r.stdout[-1500:] + r.stderr[-1500:]
        return r.stdout

    run("plan-builder/scripts/build_plan.py", tmp_path / "spec.json")
    plan, = (repo / "_plans").iterdir()
    assert '"next"' in run("plan-execute/scripts/run.py", "status", plan)
    run("plans-tidy/scripts/plans_scan.py", "--init", tmp_path / "code", "--write")
    assert "#1=harden" in run("plans-tidy/scripts/open_plans_page.py")


def _hook_file(group):
    return {m for h in group["hooks"] for m in re.findall(r"hooks/([\w.-]+)", h["command"])}


def test_card_hook_entries_match_the_exported_settings():
    """A card's hook entry must equal harness/settings.json's entry for the same hook file."""
    exported = json.loads((ROOT / "harness" / "settings.json").read_text())["hooks"]
    by_file = {}
    for event, groups in exported.items():
        for g in groups:
            for f in _hook_file(g):
                by_file.setdefault((event, f), []).append(g)
    drift = []
    for name in MODULES:
        for frag in im.fragments(im.card(name), True):
            for event, groups in frag.get("hooks", {}).items():
                for g in groups:
                    for f in _hook_file(g):
                        want = by_file.get((event, f))
                        if want and g not in want:
                            drift.append(f"{name}: {event} {f}\n  card:     {json.dumps(g)}\n  exported: {json.dumps(want[0])}")
    assert not drift, "card hook entries differ from harness/settings.json:\n" + "\n".join(drift)


def test_an_update_saves_your_edited_file_and_only_that(tmp_path):
    home = tmp_path / "claude"
    im.install("git-safety", home, dry=False, with_optional=False)
    assert not (home / "gearbox-backups").exists(), "a first install has nothing to save"
    im.install("git-safety", home, dry=False, with_optional=False)
    assert not (home / "gearbox-backups").exists(), "an equal file needs no copy"
    mine = next(p for p in sorted(home.rglob("*")) if p.is_file() and p.name != "settings.json")
    mine.write_text("my own edit")
    im.install("git-safety", home, dry=False, with_optional=False)
    saved = [p for p in (home / "gearbox-backups").rglob("*") if p.is_file()]
    assert [p.read_text() for p in saved] == ["my own edit"]
    assert mine.read_text() != "my own edit"


def test_only_safe_commands_run():
    run, show, _ = im.split_script(
        "mkdir -p ~/.claude/x && cp a ~/.claude/x/\npython3 ~/.claude/x/setup.py install\n"
        "rm -r ~/.claude/skills/x/codex\nrm -rf ~/.claude\nrm -r ~/.claude/skills\n", True)
    assert run == ["mkdir -p ~/.claude/x && cp a ~/.claude/x/", "rm -r ~/.claude/skills/x/codex"]
    assert show == ["python3 ~/.claude/x/setup.py install", "rm -rf ~/.claude", "rm -r ~/.claude/skills"]


def test_bad_settings_file_is_refused_untouched(tmp_path):
    home = tmp_path / "claude"
    home.mkdir()
    (home / "settings.json").write_text("{ not json")
    with pytest.raises(SystemExit):
        im.install("git-safety", home, dry=False, with_optional=False)
    assert (home / "settings.json").read_text() == "{ not json"


SHARED = functools.lru_cache(maxsize=None)(im.shared_parts)  # each call runs the steps of a card: once is enough


@pytest.mark.parametrize("agent", ["codex", "antigravity", "other"])
def test_another_agent_finds_every_skill_and_command(agent, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(im, "shared_parts", SHARED)
    home = tmp_path / ".claude"
    parts = {}
    for name in MODULES:
        im.install(name, home, dry=False, with_optional=True, agent=agent)
        parts.update({part: rel for part, rel, _ in im.shared_parts(name, True)})
    assert len(parts) > 100 and not (home / "settings.json").exists()
    for part, rel in parts.items():
        port = ROOT / "harness" / "skills" / part / "codex" / "SKILL.md"
        if agent == "codex" and port.is_file():
            assert (tmp_path / ".codex/skills" / part / "SKILL.md").read_bytes() == port.read_bytes()
            continue
        text = (tmp_path / ".agents/skills" / part / "SKILL.md").read_text(encoding="utf-8")
        _, front, body = text.split("---\n", 2)
        name, about = front.splitlines()
        about = json.loads(about.removeprefix("description: "))  # a JSON string is valid YAML
        assert name == f"name: {part}" and 5 <= len(about) <= 1024, front
        typed = "\ndisable-model-invocation: true" in (home / rel).read_text(encoding="utf-8").split("---\n")[1]
        assert about.startswith("Use only when the user types its name.") == typed
        assert f"Read `~/.claude/{rel}` now" in body and (home / rel).is_file()


def test_another_agent_gets_an_update_and_keeps_your_edit(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    home, mine = tmp_path / ".claude", tmp_path / ".agents/skills/blindspot/SKILL.md"
    im.install("investigation", home, dry=True, with_optional=False, agent="other")
    assert not mine.exists() and not home.exists(), "a dry run wrote a file"
    im.install("investigation", home, dry=False, with_optional=False, agent="other")
    first = mine.read_text()
    im.install("investigation", home, dry=False, with_optional=False, agent="other")
    assert mine.read_text() == first and not (home / "gearbox-backups").exists()
    mine.write_text("my edit")
    im.install("investigation", home, dry=False, with_optional=False, agent="other")
    assert mine.read_text() == first
    assert [p.read_text() for p in home.glob("gearbox-backups/*/other/blindspot/SKILL.md")] == ["my edit"]
    capsys.readouterr()
    im.install("git-safety", home, dry=False, with_optional=False, agent="codex")
    assert "your agent gets nothing from it" in capsys.readouterr().out
    im.remove("investigation", home, dry=False, agent="other")
    assert "rm -r ~/.agents/skills/blindspot" in capsys.readouterr().out and mine.exists()
