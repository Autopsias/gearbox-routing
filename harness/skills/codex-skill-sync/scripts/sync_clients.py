"""Check personal workflows and update installed Antigravity and Claude/GLM profiles, and list
what works in one client only (gaps).

The deployed Claude tree owns content. Client settings, plugin state and credentials
are never inputs; gaps reads the names of the hook scripts, never a value. Only previously recorded, unchanged files can be retired.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time

import yaml

import sync_from_claude as sync

CLAUDE, HOME = sync.CLAUDE, sync.HOME
GLM = HOME / ".claude-glm"
AGY = HOME / ".gemini/config"
INDEX = ".gearbox-files.json"
PROFILE_WAIT_S = 90  # one full profile check took 40 s, so 5 s failed any overlapping deploy
GLM_LOCAL = {"deploy-ha.md", "translate.md", "statusline.md", "sync-claude.md"}
ROUTING = {"model-routing.yaml", "scripts/resolve_route.py", "scripts/resolve_route_demo.py", "scripts/test_resolve_route.py"}
Payload = Path | bytes
# Functions of Claude Code with no plain equivalent elsewhere. A question box, a subagent or an
# artifact page has one (ask in text, the client's own subagent, an HTML file), so it is no gap.
NO_EQUIVALENT = re.compile(r"`(Workflow|ScheduleWakeup|CronCreate|Monitor)\b")
ONLY_IN = re.compile(r"\*\*Only in ([^*]+)\.\*\* (.+)")
OWN_GUIDE = "references/plan-clients.md"  # a skill that names it sends each client to its own steps


def glm_files(personal: dict[str, Path]) -> dict[str, Payload]:
    """Use tracked support files, never the synced/ plugin cache or an entire profile."""
    tracked = subprocess.run(
        ["git", "-C", str(CLAUDE), "ls-files", "-z", "--", "commands", "skills", "agents",
         "references", "hooks/*.sh", *sorted(ROUTING)], check=True, stdout=subprocess.PIPE,
    ).stdout
    files: dict[str, Payload] = {}
    for rel in os.fsdecode(tracked).split("\0"):
        p = Path(rel)
        if not rel or not allowed(GLM, p) or (CLAUDE / p).is_symlink():
            continue
        files[rel] = CLAUDE / p
    # Vendor skills may be links supplied by the installer, outside git.
    for source in personal.values():
        if source.name != "SKILL.md" or not source.parent.is_symlink():
            continue
        files[str(source.relative_to(CLAUDE))] = source
        for sub in ("references", "scripts", "assets", "agents"):
            for f in (source.parent / sub).rglob("*"):
                if f.is_file() and not f.is_symlink() and "__pycache__" not in f.parts:
                    files[str(f.relative_to(CLAUDE))] = f
    return files


def allowed(root: Path, p: Path) -> bool:
    if p.is_absolute() or ".." in p.parts or len(p.parts) < 2:
        return root == GLM and str(p) == "model-routing.yaml"
    tree, name, *rest = p.parts
    if root == AGY:
        return ((tree == "skills" and rest == ["SKILL.md"]) or
                (tree == "rules" and not rest and name.startswith("gearbox-") and name.endswith(".md")))
    if tree == "commands":
        return name not in GLM_LOCAL and p.suffix == ".md"
    if tree == "skills":
        return bool(rest) and name != "synced" and not name.startswith(".") and rest[0] != "codex"
    if tree == "agents":
        return name != "archive" and p.suffix == ".md"
    return tree == "references" or str(p) in ROUTING or (tree == "hooks" and not rest and p.suffix == ".sh")


def read_record(path: Path) -> dict:
    try:
        record = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        raise ValueError(f"unreadable record: {path}") from exc
    if not isinstance(record, dict):
        raise ValueError(f"invalid record: {path}")
    return record


def imported_skills() -> set[str]:
    path = AGY / "skills.json"
    if not path.is_file():
        return set()
    config = read_record(path)
    names: set[str] = set()
    for entry in config.get("entries", []):
        if (AGY / Path(entry["path"]).expanduser()).resolve() != (CLAUDE / "skills").resolve():
            continue
        available = {p.parent.name for p in (CLAUDE / "skills").glob("*/SKILL.md")}
        names.update(available.intersection(entry.get("include_only", available)) - set(entry.get("exclude", [])))
    return names - set(config.get("exclude", []))


def agy_files(personal: dict[str, Path]) -> dict[str, Payload]:
    """Keep native imports and hand-written forwarders. Supply missing commands as skills."""
    files: dict[str, Payload] = {}
    imported = imported_skills()
    for name, source in personal.items():
        dest = AGY / "skills" / name / "SKILL.md"
        if name in imported or (dest.exists() and dest.samefile(source)):
            continue
        native = HOME / ".gemini/antigravity-cli/skills" / name / "SKILL.md"
        if native.is_file() and native.samefile(source):
            continue
        if dest.is_file() and f"canonical instructions at `{source}` verbatim." in dest.read_text():
            continue
        front, _ = sync.split_front_matter(source.read_text())
        desc = sync.clean_description(front.get("description", "")) or name.replace("-", " ")
        header = yaml.safe_dump({"name": name, "description": desc[:240]}, sort_keys=False, allow_unicode=True)
        files[str(dest.relative_to(AGY))] = (
            f"---\n{header}---\n\n# {name}\n\n"
            f"Follow `{sync.source_label(source)}` with the requested arguments. "
            "Resolve references beside that source. Use Antigravity tools and project instructions. "
            "If a required capability is missing, report the gap. Do not claim a skipped check passed.\n"
        ).encode()
    for rule in (CLAUDE / "rules").glob("*.md"):
        text = re.sub(r"<!-- claude-only -->.*?<!-- /claude-only -->|<!-- codex-only.*?-->", "",
                      rule.read_text(), flags=re.S).strip()
        if text:
            files[f"rules/gearbox-{rule.name}"] = ("---\ntrigger: always_on\n---\n" + text + "\n").encode()
    return files


def fingerprint(src: Payload) -> str:
    content = src.read_bytes() if isinstance(src, Path) else src
    executable = isinstance(src, Path) and bool(src.stat().st_mode & stat.S_IXUSR)
    return hashlib.sha256(content).hexdigest() + ("+x" if executable else "")


def install(path: Path, src: Payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        pending = Path(tmp) / "new"
        if isinstance(src, Path):
            shutil.copyfile(src, pending)
            pending.chmod(0o700 if src.stat().st_mode & stat.S_IXUSR else 0o600)
        else:
            pending.write_bytes(  # single-writer: private temporary directory inside the locked profile
                src)  # path-contained: fixed filename under mkdtemp
            pending.chmod(0o600)
        pending.replace(path)  # single-writer: profile lock held across comparison and install


def changes(root: Path, files: dict[str, Payload], previous: dict[str, str]):
    desired = {}
    updates, conflicts = [], []
    for rel in sorted(files.keys() | previous.keys()):
        dest = root / rel
        if not allowed(root, Path(rel)):
            raise ValueError(f"unmanaged path {rel}")
        sync.require_safe_destination(dest, root)
        if rel in files:
            desired[rel] = fingerprint(files[rel])
        current = fingerprint(dest) if dest.exists() else None
        if current == desired.get(rel):
            continue
        if current and current != previous.get(rel) and (root == AGY or (root / INDEX).exists()):
            conflicts.append(rel)
        else:
            updates.append(rel)
    return desired, updates, conflicts


def reconcile(root: Path, files: dict[str, Payload], apply: bool) -> bool:
    index = root / INDEX
    sync.require_safe_destination(index, root)
    previous = read_record(index) if index.exists() else {}
    desired, updates, conflicts = changes(root, files, previous)
    print(f"  {len(files)} shared files, {len(updates)} changes, {len(conflicts)} local conflicts")
    for rel in conflicts:
        print(f"  local edit preserved: {rel}")
    if conflicts or not apply:
        for rel in updates[:10]:
            print(f"  pending: {rel}")
        return not (conflicts or updates)
    backup = None
    for rel in updates:
        dest = root / rel
        if dest.exists():
            if backup is None:
                backup = Path(tempfile.mkdtemp(prefix=".gearbox-backup-", dir=root))
                print(f"  originals: {backup}")
            saved = backup / rel
            if not saved.resolve().is_relative_to(backup):
                raise ValueError(f"invalid backup path: {rel}")
            saved.parent.mkdir(parents=True, exist_ok=True)
            if rel not in files:
                dest.rename(saved)  # single-writer: archive only unchanged managed files
                continue
            shutil.copy2(dest, saved)  # path-contained: resolved under the private backup directory above
            if fingerprint(dest) != fingerprint(saved):
                raise ValueError(f"backup mismatch: {rel}")
        install(dest, files[rel])
        if fingerprint(dest) != desired[rel]:
            raise ValueError(f"verification failed: {rel}")
    if previous != desired:
        install(index, json.dumps(desired, sort_keys=True, indent=2).encode())
    return True


def lock_profile(fd: int, apply: bool) -> None:
    """Readers can overlap. Give an active sync up to PROFILE_WAIT_S to finish."""
    mode = fcntl.LOCK_EX if apply else fcntl.LOCK_SH
    deadline = time.monotonic() + PROFILE_WAIT_S
    while True:
        try:
            fcntl.flock(fd, mode | fcntl.LOCK_NB)
            return
        except BlockingIOError as exc:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"profile busy after {PROFILE_WAIT_S} seconds") from exc
            time.sleep(min(0.1, remaining))


def check_profile(root: Path, personal: dict[str, Path], apply: bool) -> bool:
    if root.resolve() != root.absolute():
        raise ValueError(f"refusing redirected client root: {root}")
    fd = os.open(root, os.O_RDONLY)
    try:
        lock_profile(fd, apply)
        if root == GLM:
            if "@~/.claude/CLAUDE.md" not in (root / "CLAUDE.md").read_text().splitlines():
                raise ValueError("CLAUDE.md does not import Gearbox")
            if not (root / "rules").samefile(CLAUDE / "rules"):
                raise ValueError("rules do not point to Gearbox")
            files = glm_files(personal)
        else:
            if not (root / "AGENTS.md").samefile(CLAUDE / "CLAUDE.md"):
                raise ValueError("AGENTS.md does not point to Gearbox")
            files = agy_files(personal)
        return reconcile(root, files, apply)
    finally:
        os.close(fd)


def codex_current(name: str, source: Path, enabled: set[tuple[str, Path]]) -> bool:
    dest = sync.RENAME.get(name, name)
    port = CLAUDE / "skills" / dest / "codex" / "SKILL.md"
    if port.is_file():
        target = sync.CODEX_PORTS / dest / "SKILL.md"
        return (dest, target.resolve()) in enabled and target.read_bytes() == port.read_bytes()
    target = sync.DEST / dest / "SKILL.md"
    if (dest, target.resolve()) not in enabled or not target.is_file():
        return False
    if target.samefile(source):
        return True
    rendered = sync.rendered_skill(dest, source)
    return target.read_text() == rendered and not sync.changed_support_files(source, target, rendered)


def check_codex(personal: dict[str, Path]) -> bool:
    sys.path.insert(0, str(CLAUDE / "scripts"))
    from codex_parity import catalog

    skills = catalog(Path.cwd())["skills"]
    enabled = {(s["name"], Path(s["path"]).resolve()) for s in skills if s["enabled"]}
    missing = [sync.RENAME.get(n, n) for n, p in personal.items() if not codex_current(n, p, enabled)]
    print(f"Codex: {len(personal) - len(missing)}/{len(personal)} enabled and current")
    if missing:
        print("  missing, stale or disabled: " + ", ".join(sorted(missing)))
    return not missing


def hook_scripts(path: Path) -> set[str]:
    """Names of the Gearbox hook scripts that a client registers."""
    data = read_record(path)
    names = re.findall(r"[\w-]+\.(?:py|sh)\b", json.dumps(data.get("hooks", data)))
    return {n for n in names if (CLAUDE / "hooks" / n).is_file()}


def gaps(personal: dict[str, Path]) -> None:
    """List what does not work in every client (vision). Report only: a gap may merge
    when the skill says so and names the client to use, in one line: **Only in X.** In Y, do Z."""
    print("Gaps between the clients:")
    ours = hook_scripts(CLAUDE / "settings.json")
    for name, path in (("Codex", HOME / ".codex/hooks.json"), ("Antigravity", AGY / "hooks.json")):
        if path.is_file():
            missing = sorted(ours - hook_scripts(path))
            print(f"  {name}: {len(missing)} of {len(ours)} hooks do not run: {', '.join(missing)}")
    print("  Claude/GLM: hooks not compared, its settings file can hold keys")
    for name, source in sorted(personal.items()):
        text = source.read_text()
        if said := ONLY_IN.search(text):
            print(f"  {name}: only in {said[1]}. {said[2]}")
        elif (used := sorted(set(NO_EQUIVALENT.findall(text)))) and OWN_GUIDE not in text:
            print(f"  {name}: NOT DECLARED, it uses {', '.join(used)} of Claude Code")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="apply updates with backups, otherwise report only")
    args = parser.parse_args()
    if CLAUDE != HOME / ".claude" or CLAUDE.is_symlink() or not (CLAUDE / "CLAUDE.md").is_file():
        parser.error("run against the deployed ~/.claude tree only")
    personal = sync.personal()
    if not personal or not all(p.is_file() for p in personal.values()):
        parser.error("empty or incomplete shared source")
    print(f"Claude: {len(personal)} personal workflows")
    ok = True
    for name, root in (("Antigravity", AGY), ("Claude/GLM", GLM)):
        if not root.is_dir():
            print(f"{name}: no profile, skipped")
            continue
        print(f"{name} ({'apply' if args.apply else 'check'}):")
        try:
            if not check_profile(root, personal, args.apply):
                ok = False
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, KeyError, TypeError) as exc:
            print(f"  {name} failed: {exc}", file=sys.stderr)
            ok = False
    if shutil.which("codex"):
        try:
            if not check_codex(personal):
                ok = False
        except (OSError, ValueError, ImportError, KeyError, RuntimeError) as exc:
            print(f"Codex discovery failed: {exc}", file=sys.stderr)
            ok = False
    else:
        print("Codex: CLI unavailable, discovery skipped")
    if not args.apply:
        try:
            gaps(personal)
        except (OSError, ValueError, TypeError) as exc:
            print(f"Gaps not listed: {exc}", file=sys.stderr)
            ok = False
    return int(not ok)


if __name__ == "__main__":
    sys.exit(main())
