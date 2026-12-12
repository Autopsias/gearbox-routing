"""Refresh only recorded installs. Exercise the real installers in a temporary home."""
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
CONSENT = "--i-understand-this-mutates-live-home"


def update(home, *args):
    return subprocess.run([sys.executable, ROOT / "scripts/update.py", "--offline", *args],
                          env={**os.environ, "HOME": str(home)}, capture_output=True, text=True)


def test_update_installed_clients(tmp_path):
    profiles = {".claude": ("claude", "anthropic"), ".claude-glm": ("claude", "zai"),
                ".codex": ("codex", "openai"), ".gemini/config": ("antigravity", "gemini")}
    policies = {}
    skills = []
    for path, (platform, provider) in profiles.items():
        dest = tmp_path / path
        dest.mkdir(parents=True)
        subprocess.run(["bash", ROOT / "install.sh", "--target-home", dest,
                        "--platform", platform, "--provider", provider, "--accept-example-profile", CONSENT],
                       env={**os.environ, "HOME": str(tmp_path)}, check=True, capture_output=True)
        policy = dest / "claude/model-routing.yaml"
        policies[policy] = b"# local policy\n" + policy.read_bytes().replace(b"active_provider: ", b"active_provider:   ")
        policy.write_bytes(policies[policy])
        skill = dest / "skills/routing-update/SKILL.md"
        skill.write_text("stale")
        skills.append(skill)
    preview = update(tmp_path)
    assert preview.returncode == 0, preview.stderr
    assert all(str(tmp_path / path) in preview.stdout for path in profiles)
    assert update(tmp_path, "--apply").returncode != 0
    assert all(s.read_text() == "stale" for s in skills)
    result = update(tmp_path, "--apply", CONSENT)
    assert result.returncode == 0, result.stdout + result.stderr
    assert " ".join(result.stdout.split()).count("guard: PASS") == 4
    assert all(p.read_bytes() == expected for p, expected in policies.items())
    shipped = (ROOT / "claude/skills/routing-update/SKILL.md").read_bytes()
    assert all(s.read_bytes() == shipped for s in skills)
    assert all(next(s.parent.glob("SKILL.md.bak-*")).read_text() == "stale" for s in skills)
    shared = tmp_path / "shared"
    skills[0].parent.rename(shared)
    skills[0].parent.symlink_to(shared)
    skills[0].write_text("shared copy")
    assert update(tmp_path, "--apply", CONSENT).returncode != 0
    assert skills[0].read_text() == "shared copy"


def test_leaves_unmanaged_home_untouched(tmp_path):
    policy = tmp_path / ".claude/claude/model-routing.yaml"
    policy.parent.mkdir(parents=True)
    policy.write_text("local")
    result = update(tmp_path, "--apply", CONSENT)
    assert result.returncode == 0 and "No installed" in result.stdout
    assert policy.read_text() == "local"
    assert not (tmp_path / ".codex").exists()


def test_refresh_runs_the_new_version_and_refuses_dirty_checkout(tmp_path):
    repo = tmp_path / "origin"
    checkout = tmp_path / "checkout"
    def git(root, *args):
        subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.org",
                        *args], cwd=root, check=True, capture_output=True)

    git(tmp_path, "init", "-b", "master", repo)
    (repo / "scripts").mkdir()
    script = repo / "scripts/update.py"
    script.write_bytes((ROOT / "scripts/update.py").read_bytes())
    git(repo, "add", "scripts/update.py")
    git(repo, "commit", "-m", "original")
    git(tmp_path, "clone", repo, checkout)
    script.write_text('print("refreshed updater")')
    git(repo, "commit", "-am", "release")
    routing = tmp_path / ".codex/claude"
    routing.mkdir(parents=True)
    (routing / ".gearbox-install-ledger").write_text("created\tclaude/model-routing.yaml\t\n")
    (routing / "model-routing.yaml").write_text("active_provider: openai\n")
    args = [sys.executable, checkout / "scripts/update.py", "--apply", CONSENT]
    env = {**os.environ, "HOME": str(tmp_path)}
    local = checkout / "local-note"
    local.write_text("keep")
    assert subprocess.run(args, env=env, capture_output=True).returncode != 0
    assert local.read_text() == "keep"
    local.rename(tmp_path / "kept-note")
    result = subprocess.run(args, env=env, capture_output=True, text=True, check=True)
    assert "refreshed updater" in result.stdout
