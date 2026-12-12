"""Exercise the actual client command with isolated profiles and no provider settings."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

HERE = Path(__file__).parent
ROOT = HERE.parents[2]


def write(p: Path, text: str):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


def git(cd: Path, *args: str):
    subprocess.run(["git", "init", "-q"] if not args else ["git", *args], cwd=cd, check=True)


@pytest.fixture
def home(tmp_path: Path):
    home = tmp_path.resolve()
    cd = home / ".claude"
    glm = home / ".claude-glm"
    agy = home / ".gemini/config"
    write(cd / "CLAUDE.md", "# Shared")
    write(cd / "rules/shared.md", "Always check.\n<!-- claude-only -->skip<!-- /claude-only -->")
    write(cd / "skills/demo/SKILL.md", "---\nname: demo\ndescription: Try demo\n---\nshared")
    write(cd / "skills/demo/codex/SKILL.md", "Codex only")
    write(cd / "commands/ship-tail.md", "---\ndescription: Deliver\n---\nversion one")
    write(cd / "commands/bmad-project.md", "project-specific")
    write(cd / "references/guide.md", "shared reference")
    write(cd / "agents/example.md", "shared agent")
    write(cd / "model-routing.yaml", "profile")
    write(cd / "scripts/resolve_route.py", "resolver")
    write(glm / "CLAUDE.md", "@~/.claude/CLAUDE.md\nGLM override")
    (glm / "rules").symlink_to(cd / "rules")
    write(glm / "commands/ship-tail.md", "old copy")
    write(glm / "commands/translate.md", "GLM custom")
    write(glm / "agents/archive/extra.md", "archived")
    write(glm / "skills/synced/cache", "owned by another tool")
    write(agy / "skills.json", '{"entries": [{"path": "../../.claude/skills"}]}')
    (agy / "AGENTS.md").symlink_to(cd / "CLAUDE.md")
    write(cd / "scripts/pyres", "#!/bin/sh\nprintf '%s\\n' '" + sys.executable + "'\n")
    (cd / "scripts/pyres").chmod(0o755)
    scripts = cd / "skills/codex-skill-sync/scripts"
    scripts.mkdir(parents=True)
    for name in ("sync_from_claude.py", "sync_clients.py"):
        shutil.copy2(HERE / name, scripts)
    git(cd)
    git(cd, "add", "skills", "commands", "references", "agents", "model-routing.yaml", "scripts")
    return home


def run(home: Path, *args: str, code: int = 0):
    env = {"HOME": str(home), "PATH": os.defpath, "CLAUDE_DIR": str(home / ".claude")}
    proc = subprocess.run(["bash", ROOT / "scripts/gearbox", "clients", *args],
                          capture_output=True, text=True, env=env)
    assert proc.returncode == code, proc.stdout + proc.stderr
    return proc.stdout + proc.stderr


def test_update_and_retire_only_owned_files(home: Path):
    agy = home / ".gemini/config"
    glm = home / ".claude-glm"
    cd = home / ".claude"
    wrapper = agy / "skills/ship-tail/SKILL.md"
    dest = glm / "commands/ship-tail.md"
    assert "pending:" in run(home, code=1)
    assert not wrapper.exists() and dest.read_text() == "old copy"
    run(home, "--apply")
    assert "~/.claude/commands/ship-tail.md" in wrapper.read_text()
    assert not (agy / "skills/demo").exists() and not (agy / "skills/bmad-project").exists()
    assert (agy / "rules/gearbox-shared.md").read_text() == "---\ntrigger: always_on\n---\nAlways check.\n"
    assert next(glm.glob(".gearbox-backup-*/commands/ship-tail.md")).read_text() == "old copy"
    for path in ("skills/demo/SKILL.md", "commands/ship-tail.md", "agents/example.md",
                 "model-routing.yaml", "scripts/resolve_route.py", "references/guide.md"):
        assert (glm / path).read_bytes() == (cd / path).read_bytes()
    assert not (glm / "skills/demo/codex").exists()
    assert run(home).count("0 changes, 0 local conflicts") == 2
    write(cd / "commands/ship-tail.md", "---\ndescription: Updated\n---\nversion two")
    run(home, "--apply")
    assert "Updated" in wrapper.read_text() and "version two" in dest.read_text()
    git(cd, "rm", "-qf", "commands/ship-tail.md")
    run(home, "--apply")
    assert not wrapper.exists() and not dest.exists()
    assert "version two" in [p.read_text().splitlines()[-1] for p in glm.glob(".gearbox-backup-*/commands/ship-tail.md")]
    assert (glm / "commands/translate.md").read_text() == "GLM custom"
    assert (glm / "agents/archive/extra.md").read_text() == "archived"
    assert (glm / "skills/synced/cache").read_text() == "owned by another tool"
    assert (glm / "CLAUDE.md").read_text().endswith("GLM override")


def test_local_conflict_is_reported_without_blocking_other_profile(home: Path):
    run(home, "--apply")
    local = home / ".claude-glm/commands/ship-tail.md"
    write(local, "local edit")
    write(home / ".claude/commands/ship-tail.md", "---\ndescription: New\n---\nchanged")
    assert "local edit preserved" in run(home, "--apply", code=1)
    assert local.read_text() == "local edit"
    assert "New" in (home / ".gemini/config/skills/ship-tail/SKILL.md").read_text()


def test_refuse_redirected_destination_and_invalid_state(home: Path):
    outside = home / "other"
    outside.mkdir()
    (home / ".gemini/config/skills").symlink_to(outside)
    write(home / ".claude-glm/.gearbox-files.json", '{"../outside": "invalid"}')
    report = run(home, "--apply", code=1)
    assert "symlink" in report and "unmanaged path" in report
    assert not list(outside.iterdir())


def test_codex_enabled_wrong_path_and_old_body_are_not_current(home: Path, monkeypatch):
    monkeypatch.syspath_prepend(str(HERE))
    import sync_clients as clients

    source = home / ".claude/skills/generic/SKILL.md"
    write(source, "shared")
    target = home / ".agents/skills/generic/SKILL.md"
    monkeypatch.setattr(clients, "CLAUDE", home / ".claude")
    monkeypatch.setattr(clients.sync, "DEST", home / ".agents/skills")
    enabled = {("generic", target)}
    write(target, "previous text")
    assert not clients.codex_current("generic", source, enabled)
    write(target, clients.sync.rendered_skill("generic", source))
    assert clients.codex_current("generic", source, enabled)
    assert not clients.codex_current("generic", source, {("generic", source)})
    assert not clients.codex_current("generic", source, set())
    write(source.parent / "references/new.md", "updated")
    assert not clients.codex_current("generic", source, enabled)
