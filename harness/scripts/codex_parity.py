#!/usr/bin/env python3
"""Check what the installed Codex CLI actually sees. Only --install-hooks edits hooks.json."""
from __future__ import annotations

import argparse
import copy
import fcntl
import json
import os
import re
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import tomllib

ROOT = Path(__file__).resolve().parents[1]
HOOKS = (
    ("PreToolUse", "^apply_patch$", "domain-contract-guard.py"),
    ("Stop", None, "turnend-guard.py"),
)
DEPENDENCIES = ("pr", "test-orchestrate", "ci-orchestrate")
SPECIALISTS = ("ci-infrastructure-builder", "linting-fixer")


def command(script):
    # GUI sessions can inherit macOS Python 3.9, which cannot parse the project checks.
    prefix = 'py="$HOME/.claude/.venv/bin/python"; [ -x "$py" ] || py=python3; '
    guard = " || exit 2" if script == "domain-contract-guard.py" else ""
    return prefix + f'"$py" "$HOME/.claude/hooks/{script}" --codex' + guard


def registrations(data, home):
    """Replace just the known standalone legacy entry. Never change trust or unrelated hooks."""
    groups = data.setdefault("hooks", {})
    legacy = {"matcher": "Write|Edit|MultiEdit",
              "hooks": [{"type": "command", "command": str(home / ".codex/hooks/safe-refactor-advisory.sh")}]}
    for event, matcher, script in HOOKS:
        rows = groups.setdefault(event, [])
        entry = {"hooks": [{"type": "command", "command": command(script)}]}
        if matcher:
            entry["matcher"] = matcher
        if entry in rows:
            continue
        if any(command(script) == hook.get("command") for row in rows for hook in row["hooks"]):
            raise ValueError(f"{event} already has a customized {script} registration")
        # Codex keys trust by row index. Moving a neighbor would invalidate its approval.
        if event == "PreToolUse" and legacy in rows:
            rows[rows.index(legacy)] = entry
        else:
            rows.append(entry)
    return data


def install(path):
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError("Refusing to replace a linked Codex hook file or directory")
    with (path.parent / ".gearbox-hooks.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            _install_locked(path)
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _install_locked(path):
    try:
        before = path.read_bytes() if path.exists() else None
        original = json.loads(before) if before is not None else {}
    except (OSError, ValueError) as exc:
        raise ValueError(f"Cannot read {path}. No hooks changed.") from exc
    if not isinstance(original, dict):
        raise ValueError("Invalid Codex hooks document")
    new = registrations(copy.deepcopy(original), path.parent.parent)
    if new == original:
        print("Codex registrations unchanged")
        return
    if before is not None:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix="gearbox-hooks-backup-", delete=False) as backup:
            backup.write(before)
            print(f"Original hook file saved to {backup.name}")
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        pending = Path(tmp) / "hooks.json"
        pending.write_text(  # single-writer: private temporary directory
            json.dumps(new, ensure_ascii=False, indent=2) + "\n")  # path-contained: fixed file inside mkdtemp
        pending.chmod(0o600)
        if path.is_symlink() or (path.read_bytes() if path.exists() else None) != before:
            raise ValueError("Codex hooks changed during installation. Recheck the file.")
        pending.replace(path)  # single-writer: install holds .gearbox-hooks.lock across read and replace
    print("Review the Gearbox PreToolUse and Stop entries in Codex /hooks.")


def rpc(server, index, method, params):
    request = {"method": method, "params": params}
    if index is not None:
        request["id"] = index
    print(json.dumps(request), file=server.stdin, flush=True)
    if index is None:
        return
    for line in server.stdout:
        reply = json.loads(line)
        if reply.get("id") == index:
            if "result" not in reply:
                raise ValueError(f"Codex rejected {method}")
            return reply["result"]
    raise ValueError(f"Codex closed before replying to {method}")


# Only a stop for a Codex that hangs. The same check took from 1 s to over 30 s within one hour on a
# loaded Mac, with under 1 s of CPU, so the 30 s of before failed at random.
REPLY_LIMIT_S = 120


def catalog(cwd):
    # Keep stdin open until each response arrives. EOF cancels outstanding requests.
    with subprocess.Popen(["codex", "app-server", "--stdio"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, text=True) as server:
        stopped = threading.Event()  # set before the kill: the timer thread can still be alive after it
        timer = threading.Timer(REPLY_LIMIT_S, lambda: (stopped.set(), server.kill()))
        timer.start()
        try:
            rpc(server, 0, "initialize", {"clientInfo": {"name": "gearbox", "version": "1"},
                                          "capabilities": {"experimentalApi": True}})
            rpc(server, None, "initialized", {})
            result = {}
            for index, name in enumerate(("skills", "hooks"), 1):
                response = rpc(server, index, name + "/list", {"cwds": [str(cwd)]})
                row, = response["data"]
                if row.get("errors"):
                    raise ValueError(f"Codex reported {len(row['errors'])} {name} discovery errors")
                result[name] = row[name]
            return result
        except (OSError, ValueError) as exc:
            if not stopped.is_set():
                raise
            raise ValueError(f"Codex did not answer within {REPLY_LIMIT_S} seconds") from exc
        finally:
            server.terminate()
            try:
                server.wait(timeout=3)
            except subprocess.TimeoutExpired:
                server.kill()
            timer.cancel()


# Recognize direct calls, interpreters and the path assignments in Gearbox launchers.
# Never evaluate shell code or expand arbitrary environment variables.
_LAUNCH = re.compile(
    r'(?:^|[;&|\n])\s*(?:exec\s+)?'
    r'(?:(?:\w+=)|(?:(?:\S*/)?(?:ba|z)?sh|(?:\S*/)?python[\d.]*|node|"?\$py"?)\s+)?'
    r'["\']?([^\s"\';|&]+/hooks/[\w.-]+)(?=["\'\s;|&]|$)'
)


def missing_targets(hooks, home):
    roots = (home / "hooks", home.parent / ".claude/hooks")
    for hook in hooks:
        if not hook.get("enabled"):
            continue
        command_text = hook.get("command") or ""
        for raw in dict.fromkeys(_LAUNCH.findall(command_text)):
            path = Path(re.sub(r"^(?:~|\$HOME|\$\{HOME\})(?=/)", lambda _: str(home.parent), raw))
            if path.parent in roots and not path.is_file():
                yield f"{hook['eventName']}: missing local hook script {path}"


def problems(snapshot, ports, home):
    yield from missing_targets(snapshot["hooks"], home)
    for name in DEPENDENCIES:
        if sum(s["name"] == name and s["enabled"] for s in snapshot["skills"]) != 1:
            yield f"ship-tail needs one enabled {name} skill"
    for name in ports:
        matches = [s for s in snapshot["skills"] if s["name"] == name and s["enabled"]]
        expected = home / "skills" / name / "SKILL.md"
        if len(matches) != 1 or Path(matches[0]["path"]).resolve() != expected.resolve():
            yield f"{name}: expected one enabled skill at {expected}"
    for event, matcher, script in HOOKS:
        matches = [h for h in snapshot["hooks"] if h["eventName"] == event[0].lower() + event[1:]
                   and h.get("command") == command(script) and h.get("matcher") == matcher]
        if len(matches) != 1:
            yield f"{event}: expected one {script} registration. Check --install-hooks."
        elif not matches[0]["enabled"] or matches[0]["trustStatus"] not in ("trusted", "managed"):
            yield f"{event}: {script} disabled or awaiting review in /hooks"


def local_problems(home):
    instructions = home / "AGENTS.md"
    if not instructions.is_file() or instructions.read_bytes() != (ROOT / "codex/global-instructions.md").read_bytes():
        yield f"{instructions} differs from Gearbox instructions"
    for name in SPECIALISTS:
        path = home / "agents" / f"{name}.toml"
        if not path.is_file() or tomllib.loads(path.read_text()).get("name") != name:
            yield f"ci-orchestrate: missing {name} definition. Use local checks."


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install-hooks", action="store_true", help="Back up and register checks without trusting them")
    args = parser.parse_args()
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    if args.install_hooks:
        if ROOT != (Path.home() / ".claude").resolve() or home != Path.home() / ".codex":
            raise ValueError("Install only from the deployed ~/.claude tree into the default Codex home")
        for _, _, script in HOOKS:
            if not (ROOT / "hooks" / script).is_file():
                raise ValueError(f"Missing Gearbox hook {script}")
        install(home / "hooks.json")
    ports = sorted(p.parents[1].name for p in (ROOT / "skills").glob("*/codex/manifest.toml"))
    if not ports:
        raise ValueError("No Gearbox Codex manifests found")
    snapshot = catalog(Path.cwd())
    findings = list(problems(snapshot, ports, home))
    findings.extend(local_problems(home))
    print(f"Codex discovery: {len(ports)} dedicated skills, {len(HOOKS)} required hooks, "
          f"{len(snapshot['hooks'])} hooks discovered, {len(findings)} problems")
    for line in findings:
        print("  " + line)
    return int(bool(findings))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        sys.exit(f"Codex check could not finish: {exc}")
