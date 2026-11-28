#!/usr/bin/env python3
"""Fail on repo rot that repo_inventory.py reports. Standard library only."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INVENTORY = ROOT / "claude" / "skills" / "repo-review" / "scripts" / "repo_inventory.py"
# Temporary: harness/ is an export, so this TOC is fixed at the source. Remove after the next export.
TOC_ALLOWED = {"harness/skills/trust-run/references/_evals.md"}


def problems(data: dict) -> list[str]:
    found = [f"broken link: {b['file']} -> {b['target']}" for b in data["rot"]["broken_markdown_links"]]
    found += [f"broken symlink: {b['path']}" for b in data["rot"]["broken_symlinks"]]
    found += [f"unreferenced fixture dir: {d}" for d in data["evals_and_tests"]["unreferenced_fixture_dirs"]]
    for w in data["agentic_surfaces"]["warnings"]:
        code, path = w["code"], w["path"]
        if code == "skill_md_over_500_lines" or (code == "reference_missing_toc" and path not in TOC_ALLOWED):
            found.append(f"{code}: {path} ({w['detail']})")
    # A scan that stopped early or saw no skill would pass while checking nothing.
    if data["repo"]["scan_truncated"]:
        found.append("scan truncated: not every file was checked")
    if not any(f["kind"] == "skill" for f in data["agentic_surfaces"]["files"]):
        found.append("no skills found: wrong root?")
    return found


def main() -> int:
    out = subprocess.run([sys.executable, str(INVENTORY), str(ROOT)], capture_output=True, text=True)
    if out.returncode != 0:
        sys.stderr.write(out.stderr)
        return out.returncode
    data = json.loads(out.stdout)
    for w in data["agentic_surfaces"]["warnings"]:
        if w["code"] == "reference_missing_toc" and w["path"] in TOC_ALLOWED:
            print(f"allowlisted warning: {w['code']}: {w['path']}")
    found = problems(data)
    for line in found:
        print(f"FAIL: {line}", file=sys.stderr)
    if not found:
        print("check_inventory: OK")
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main())
