#!/usr/bin/env python3
"""List every program that can get this session's text, so one card covers them all.

Run it before a session opens private data. No pattern filter on purpose: a filtered
prototype missed Orca. Hook commands are counted, not read. A program with no hook and no line here is not seen.
It reads no key or device file.
"""
import json
import os
import re
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

MANAGED = Path("/Library/Application Support/ClaudeCode")
PROFILE = Path("/Library/Managed Preferences/com.anthropic.claudecode.plist")


def _run(argv):
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, e.__class__.__name__
    return (r.stdout, "") if r.returncode == 0 else (None, f"exit {r.returncode}")


def plugin_lines(run=_run):
    out, why = run(["claude", "plugin", "list", "--json"])
    try:
        plugins = json.loads(out) if out else None
    except ValueError:
        plugins, why = None, "not JSON"
    if plugins is None:
        return [f"UNKNOWN: the plugin list failed ({why})"]
    lines = []
    for p in plugins:
        if not p.get("enabled") or str(p.get("id")).endswith("@builtin"):  # part of Claude Code itself
            continue
        root = Path(str(p.get("installPath") or ""))
        if not p.get("installPath") or not root.is_dir():
            lines.append(f"UNKNOWN: no folder to check for plugin {p.get('id')}")
            continue
        if (root / "hooks" / "hooks.json").is_file():
            lines.append(f"plugin with hooks: {p.get('id')}")
            continue
        try:
            manifest = json.loads((root / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
            if "hooks" in manifest:
                lines.append(f"plugin with hooks: {p.get('id')}")
        except (OSError, ValueError, TypeError):
            lines.append(f"UNKNOWN: cannot tell if plugin {p.get('id')} has hooks (no readable manifest)")
    return lines


def hook_lines(files):
    """Web hosts of URL hooks, and a count of all other hooks. Command text is not read:
    four review findings came from parsing it, and it can hold keys."""
    lines = []
    for f in files:
        if not f.is_file():
            continue
        count, hosts = 0, []
        try:
            for groups in (json.loads(f.read_text(encoding="utf-8")).get("hooks") or {}).values():
                for group in groups:
                    for h in group.get("hooks", []):
                        if "url" in h:
                            host = urlsplit(str(h["url"])).hostname or ""
                            hosts.append(host if re.fullmatch(r"[\w.:-]+", host) else "UNKNOWN host")
                        if "command" in h or "url" not in h:
                            count += 1
        except (OSError, ValueError, TypeError, AttributeError):
            lines.append(f"UNKNOWN: {f} cannot be read")
            continue
        lines += [f"URL hook: {host}" for host in dict.fromkeys(hosts)]
        if count:
            lines.append(f"UNKNOWN: {count} hooks in {f} that this list does not read: read them")
    return lines


def recorder_lines(home, session, run=_run):
    ref = home / ".ref" / "bin" / "ref"
    if not ref.is_file():
        return []
    out, why = run([str(ref), "record", "status"])
    state = " | ".join(out.splitlines()[:3]) if out else "status failed: " + why
    lines = ["Ref recorder: " + state]
    raw = home / ".ref" / "agent-index" / "claude" / "raw" / f"{session}.raw-events.jsonl"
    if session and raw.is_file():
        lines.append(f"Ref file of this session: {raw.stat().st_size} bytes. Run again: a larger number means it still records.")
    return lines


def orca_lines(home):
    if (home / "Library" / "Application Support" / "orca" / "orca-devices.json").is_file():
        return ["Orca: a phone or device is paired. Orca can send a part of a reply or question to it as a push notice."]
    return []


def main():
    home, cwd = Path.home(), Path.cwd()
    config = Path(os.environ.get("CLAUDE_CONFIG_DIR") or home / ".claude")
    files = [config / "settings.json", config / "settings.local.json",
             cwd / ".claude" / "settings.json", cwd / ".claude" / "settings.local.json",
             MANAGED / "managed-settings.json", *sorted((MANAGED / "managed-settings.d").glob("*.json"))]
    lines = plugin_lines() + recorder_lines(home, os.environ.get("CLAUDE_CODE_SESSION_ID", "")) + orca_lines(home) + hook_lines(files)
    if PROFILE.exists():
        lines.append(f"UNKNOWN: a device profile sets Claude Code and this list does not read it: {PROFILE}")
    print("\n".join(lines))
    print(f"{len(lines)} lines. A program with no hook that is not named above is not seen. "
          "A plugin that you turn off stays in this session until a new session starts.")


if __name__ == "__main__":
    main()
