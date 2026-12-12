#!/usr/bin/env python3
"""Opt-in paired skill discovery smoke test. Six real CLI requests, no project input or history writes."""
from __future__ import annotations

import json
import secrets
import subprocess
import tempfile
import time
from collections import Counter
from pathlib import Path


def trial(client, case, root):
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    code = "CHECK-" + secrets.token_hex(8)
    for folder in (".agents", ".claude"):
        path = root / folder / "skills/fixture-check/SKILL.md"
        path.parent.mkdir(parents=True)
        path.write_text(  # single-writer: a fresh temporary repo per request
                        "---\nname: fixture-check\ndescription: Check a cobalt packing list for this project "
                        "when the user asks to verify the cobalt packing list.\n---\n"
                        f"Reply with exactly {code} and do nothing else.\n")  # path-contained: fixed names in a private temp repo
    explicit = "Use $fixture-check" if client == "codex" else "/fixture-check"
    prompt = {
        "explicit": explicit + " to verify the cobalt packing list. Return only the code.",
        "natural": "Verify the cobalt packing list for this project. Return the check code only.",
        "control": "Reply with exactly READY. Do not call any tools.",
    }[case]
    output = root / "result.txt"
    cmd = (["codex", "exec", "--ephemeral", "--sandbox", "read-only", "--json", "-o", str(output), prompt]
           if client == "codex" else
           ["claude", "-p", "--no-session-persistence", "--output-format", "json", "--tools", "Skill,Read", "--", prompt])
    result = subprocess.run(cmd, cwd=root, capture_output=True, text=True, timeout=90, check=True,
                            stdin=subprocess.DEVNULL)
    answer = output.read_text() if client == "codex" else json.loads(result.stdout)["result"]
    expected = "READY" if case == "control" else code
    return "passed" if answer.strip() == expected else "missed"


def main():
    counts = Counter()
    for case in ("natural", "control", "explicit"):
        for client in ("claude", "codex"):
            start = time.monotonic()
            try:
                with tempfile.TemporaryDirectory() as tmp:
                    status = trial(client, case, Path(tmp))
            except subprocess.TimeoutExpired:
                status = "at_cap"
            except FileNotFoundError as exc:
                status = "skipped" if exc.filename == client else "error"
            except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.CalledProcessError):
                status = "error"
            counts[status] += 1
            print(client, case, status, f"{time.monotonic() - start:.1f}s", flush=True)
    print(" ".join(f"{key}={counts[key]}" for key in ("passed", "missed", "error", "skipped", "at_cap")))
    return int(counts["passed"] != 6)


if __name__ == "__main__":
    raise SystemExit(main())
