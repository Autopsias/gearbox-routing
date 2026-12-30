#!/usr/bin/env python3
"""check_stale_values.py — did a routing changeset leave superseded values behind?

Guard check (c) compares each prose consumer's `<!-- routing-ssot: vN -->` stamp VERSION
against the SSOT. It never looks at what the prose actually says. So a changeset can bump
every stamp, pass the guard, and leave every consumer skill recommending the old price,
the old cost or the old model. This closes that specific hole, mechanically.

Give it the literals the changeset superseded; it fails if any survive on a LIVE surface.

    python3 check_stale_values.py '$4.95' '$3.03' 'gpt-5.4'

Live surfaces = the SSOT `consumers:` list + the known carve-outs. Deliberately NOT
scanned (these are the append-only record or immutable pinned benchmark bundles, where
historical values are correct): `DECISION HISTORY` comment blocks,
`evals/routing/results/**`, `evals/routing/modeval-bundle/**`, `_plans/**`, `fixtures/**`.

Exit 0 = clean (the evidence that a stamp bump was honest). Exit 1 = hits. Exit 2 = usage.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

# Surfaces the SSOT `consumers:` list misses, so enumerating it alone silently skips them.
# The codex/ ports matter doubly: the plan skills are DUAL-HARNESS — run from Claude Code
# they use Anthropic models, run from Codex CLI they use OpenAI models — and the ports are
# what `gearbox deploy` renders into ~/.codex/skills, i.e. the live Codex-side authoring
# surface. Registering them properly is the actual fix; until then they are named here.
CARVE_OUTS = [
    "commands/adversarial-review.md",
    "references/adversarial-review/plan-revision-and-verify-loop.md",
    "skills/memo-loop/references/critique.md",
    "skills/memo-loop/codex/references/codex-transport.md",
    "skills/ui-craft/scripts/codex_review.sh",
    "skills/plan-execute/scripts/codex_review_backend.py",
    "scripts/codex_supervised.py",
    "skills/plan-builder/codex/SKILL.md",
    "skills/plan-execute/codex/SKILL.md",
    "skills/plan-harden/codex/SKILL.md",
    "references/plan-harden/model-lint.md",
]

SKIP_DIRS = ("evals/routing/results", "evals/routing/modeval-bundle", "_plans", "fixtures", ".git")

CONSUMER_RX = re.compile(r"^\s*(\S+):\s*\{\s*stamp:\s*([\w-]+)\s*\}", re.M)
HISTORY_START_RX = re.compile(r"^#\s*DECISION HISTORY\b")


def repo_root() -> Path:
    """CLAUDE_DIR if set, else the tree this script lives in (skills/<name>/scripts/)."""
    env = os.environ.get("CLAUDE_DIR")
    if env:
        return Path(env).expanduser()
    return Path(__file__).resolve().parents[3]


def consumer_paths(root: Path) -> list[Path]:
    """Live surfaces: SSOT `consumers:` entries + carve-outs. Missing files are skipped
    silently — a surface that does not exist is step 6's problem, not this scan's."""
    ssot = root / "model-routing.yaml"
    paths: list[Path] = []
    if ssot.is_file():
        paths.append(ssot)
        for raw, _stamp in CONSUMER_RX.findall(ssot.read_text()):
            rel = raw.replace("~/.claude/", "").lstrip("/")
            paths.append(root / rel)
    paths += [root / c for c in CARVE_OUTS]

    out, seen = [], set()
    for p in paths:
        rp = str(p)
        if rp in seen or not p.is_file():
            continue
        if any(f"/{d}/" in rp for d in SKIP_DIRS):
            continue
        seen.add(rp)
        out.append(p)
    return out


def live_lines(path: Path) -> list[tuple[int, str]]:
    """(lineno, text) for every line that is NOT inside a `# DECISION HISTORY` block.

    A history block runs from its header until the first line that is not a `#` comment —
    that is exactly how the blocks are written in model-routing.yaml.
    """
    rows, in_history = [], False
    for i, line in enumerate(path.read_text(errors="replace").splitlines(), 1):
        if HISTORY_START_RX.match(line):
            in_history = True
            continue
        if in_history:
            if line.startswith("#"):
                continue
            in_history = False
        rows.append((i, line))
    return rows


def scan(root: Path, needles: list[str]) -> list[tuple[Path, int, str, str]]:
    hits = []
    for path in consumer_paths(root):
        for lineno, text in live_lines(path):
            for needle in needles:
                if needle in text:
                    hits.append((path, lineno, needle, text.strip()))
    return hits


def main(argv: list[str]) -> int:
    needles = [a for a in argv if a != "--self-check"]
    if "--self-check" in argv:
        return self_check()
    if not needles:
        print(__doc__)
        return 2

    root = repo_root()
    surfaces = consumer_paths(root)
    print(f"-- stale-value scan: {len(needles)} literal(s) over {len(surfaces)} live surface(s) in {root}")
    hits = scan(root, needles)
    if not hits:
        print("PASS — no superseded value survives on a live surface.")
        return 0

    for path, lineno, needle, text in hits:
        rel = path.relative_to(root) if path.is_relative_to(root) else path
        print(f"FAIL {rel}:{lineno}: still contains {needle!r}\n      {text[:160]}")
    print(f"\n{len(hits)} stale value(s). Fix the prose, or say why the old value is correct there.")
    return 1


def self_check() -> int:
    """Assert the two behaviours that matter: a live hit FAILS, a history hit does NOT."""
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "model-routing.yaml").write_text(
            "version: 9\n"
            "# DECISION HISTORY (v1.1, old): terra cost $4.95 back then\n"
            "# still history — $4.95 again\n"
            "prices:\n"
            "  terra: 3.96\n"
            "consumers:\n"
            "  ~/.claude/skills/demo/SKILL.md: { stamp: prose-rationale }\n"
        )
        demo = root / "skills" / "demo"
        demo.mkdir(parents=True)
        (demo / "SKILL.md").write_text("rubric: terra costs $4.95 per task\n")

        hits = scan(root, ["$4.95"])
        got = {(h[0].name, h[1]) for h in hits}
        assert got == {("SKILL.md", 1)}, f"expected only the live consumer hit, got {got}"

        # A value present ONLY inside a history block must not fail the scan.
        assert scan(root, ["back then"]) == [], "history block was scanned — it must be skipped"

        # The SSOT's own live rows are in scope.
        assert scan(root, ["3.96"]), "live SSOT rows must be scanned"

    print("self-check PASS — live hits fail, history hits are skipped, SSOT live rows in scope.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
