#!/usr/bin/env python3
"""Check cyclomatic complexity against a ratcheting baseline.

Runs ruff's C901 rule and compares each function against
``.complexity-exceptions``. A function fails when it is absent from the
baseline, or when it scored WORSE than the baseline records. Improving a
function never fails; the baseline only ever shrinks. An entry matches one exact
qualified name (``Class.method``; a bare name is a module-level function only)
and applies only when exactly one ``def`` in the file has that name. A getter and
setter, a redefinition or if/else defs share a name, so none of them is covered.
A ruff result that matches no ``def`` line (``def`` and its name on two lines) is
not covered either.

A commit that raises its own number in the baseline passes: the list is the repo's
reviewed record, so the raise shows in the diff. The same holds for an exclude or a
``# noqa: C901``.

Companion to check_file_sizes.py / check_function_lengths.py, which own the
same ratchet for file size and function length. Shares their exclude list
(pyproject.toml ``[tool.claude-quality] exclude``) and their exit codes.

Source of truth: gearbox scripts/quality/ (deployed to ~/.claude/scripts/quality/).
Adopting repos vendor this file into tools/ via vendor_quality.py — never edit a
vendored copy; re-sync instead.

Modes:
  default            whole-project scan (CI, adoption snapshots)
  --staged           judge only the files staged in git (pre-commit hooks).
                     Files, baseline and config are read from the index, so
                     an unstaged edit does not change the result.
                     A function blocks only when this commit makes it worse:
                     over its bound AND more complex than at every commit
                     parent. Inherited debt warns and asks for a baseline
                     re-record; the CI whole-project run stays red until then.

Exit codes:
  0 - no blocking violations
  1 - blocking violations found
  2 - the check could not run: ruff or git failed, a file cannot be read, or
      the baseline or the exclude list is unusable

Usage:
  python3 tools/check_complexity.py [--project DIR] [--staged] [--generate-baseline]
"""

from __future__ import annotations

import argparse
import ast
import fnmatch
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

try:
    import tomllib
except ImportError:  # pragma: no cover - py<3.11
    try:
        import tomli as tomllib  # type: ignore[no-redef]
    except ImportError:
        tomllib = None  # type: ignore[assignment]

MAX_COMPLEXITY = 12
BASELINE_NAME = ".complexity-exceptions"

# Dirs ruff should never walk, mirroring check_file_sizes.SKIP_DIRS plus the
# worktree tree (a sibling session's checkout, not this commit's source).
SKIP_DIRS = [
    ".venv", "venv", "node_modules", "dist", "build", ".tox", "opensrc",
    ".claude/worktrees",
]

# `some_function` is too complex (13 > 12)
_MESSAGE = re.compile(r"^`(?P<func>[^`]+)` is too complex \((?P<score>\d+) > \d+\)$")


def load_excludes(project: Path) -> list[str]:
    """The [tool.claude-quality] exclude list, so all three gates share a scope."""
    pyproject = project / "pyproject.toml"
    if not pyproject.exists() or tomllib is None:
        return list(SKIP_DIRS)
    try:
        with open(pyproject, "rb") as fh:
            data = tomllib.load(fh)
    except (OSError, ValueError, RecursionError):
        return list(SKIP_DIRS)
    configured = data.get("tool", {}).get("claude-quality", {}).get("exclude", [])
    if not isinstance(configured, list):
        # A string gives one pattern per letter, and its "*" excludes every file.
        print(f"ERROR: {pyproject}: exclude is not a list", file=sys.stderr)
        raise SystemExit(2)
    return list(SKIP_DIRS) + [str(item) for item in configured]


def qualified_names(path: Path) -> dict[int, str]:
    """Line of each ``def`` -> its dotted name, so two classes cannot share one."""
    try:
        tree = ast.parse(path.read_bytes())
    except (OSError, SyntaxError, ValueError, RecursionError) as exc:
        print(f"ERROR: cannot parse {path}: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc
    names: dict[int, str] = {}
    stack: list[tuple[ast.AST, str]] = [(tree, "")]
    while stack:
        node, prefix = stack.pop()
        for child in ast.iter_child_nodes(node):
            inner = prefix
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                inner = f"{prefix}{child.name}."
                if not isinstance(child, ast.ClassDef):
                    names[child.lineno] = inner[:-1]
            stack.append((child, inner))
    return names


def run_ruff(
    cwd: Path, excludes: list[str], paths: list[str]
) -> tuple[dict[str, list[int]], dict[str, int]]:
    """``path.py::Class.method`` -> its C901 scores, and -> the defs with that name."""
    if shutil.which("ruff") is None:
        print("ERROR: ruff not found; cannot check complexity.", file=sys.stderr)
        raise SystemExit(2)

    result = subprocess.run(
        [
            # E902: without it ruff exits 0 and only warns about a file it cannot read.
            "ruff", "check", "--select", "C901,E902",
            "--config", f"lint.mccabe.max-complexity={MAX_COMPLEXITY}",
            "--exclude", ",".join(excludes),
            "--no-cache", "--output-format", "json", "--", *paths,
        ],
        cwd=cwd, capture_output=True, text=True,
    )
    # ruff exits 1 when it finds violations, which is the normal path here. For a folder
    # it cannot open it exits 0 and only prints "Encountered error".
    if (result.returncode not in (0, 1) or not result.stdout.strip()
            or "warning: Encountered error" in result.stderr):
        print(f"ERROR: ruff failed ({result.returncode}): {result.stderr.strip()}",
              file=sys.stderr)
        raise SystemExit(2)

    found: dict[str, list[int]] = {}
    defs: dict[str, int] = {}
    names: dict[Path, dict[int, str]] = {}
    for item in json.loads(result.stdout):
        if item["code"] == "E902" and Path(item["filename"]).is_symlink():
            continue  # a link holds no code; a target in the project has its own row
        match = _MESSAGE.match(item["message"])
        if match is None:
            # ponytail: an unparseable message means ruff changed its wording, or
            # could not read or parse the file. Fail loud rather than silently
            # under-reporting.
            print(f"ERROR: unrecognised ruff message: {item['filename']}: {item['message']}",
                  file=sys.stderr)
            raise SystemExit(2)
        source = Path(item["filename"]).resolve()
        rel = source.relative_to(cwd.resolve())
        if source not in names:
            names[source] = qualified_names(source)
        row = item["location"]["row"]
        func = names[source].get(row, "")
        if func.rpartition(".")[2] != match["func"]:
            # No def matched: ruff's bare name could hit an entry, so never use it alone.
            func = f"line {row}: {match['func']}"
        key = f"{rel}::{func}"
        defs[key] = list(names[source].values()).count(func)
        found.setdefault(key, []).append(int(match["score"]))
    return found, defs


def over_limit(found: dict[str, list[int]], defs: dict[str, int], baseline: dict[str, int]):
    """(key, score, bound label) for each function above its limit.

    An entry applies only to a result matched to the one def of that name. A
    shared name does not say which def was accepted.
    """
    for key, scores in sorted(found.items()):
        was = baseline.get(key) if defs[key] == 1 else None
        label = f"LIMIT={MAX_COMPLEXITY}" if was is None else f"baseline={was}"
        if defs[key] != 1:
            why = f"{defs[key]} defs have this name" if defs[key] else "it matches no def line"
            label += f"; {why}, so no entry covers it"
        for score in scores:
            if score > (MAX_COMPLEXITY if was is None else was):
                yield key, score, label


def scan(project: Path) -> tuple[dict[str, list[int]], dict[str, int]]:
    return run_ruff(project, load_excludes(project), ["."])


def load_baseline(project: Path) -> dict[str, int]:
    path = project / BASELINE_NAME
    if not path.exists():
        return {}
    baseline: dict[str, int] = {}
    try:
        for e in json.loads(path.read_text(encoding="utf-8")).get("exceptions", []):
            key = f"{e['file']}::{e['function']}"
            if key in baseline or not isinstance(e["complexity"], int):
                raise ValueError(f"{key} is listed twice or its complexity is not an integer")
            baseline[key] = e["complexity"]
    except (OSError, ValueError, RecursionError, AttributeError, KeyError, TypeError) as exc:
        print(f"ERROR: unusable {path}: {exc!r}", file=sys.stderr)
        raise SystemExit(2) from exc
    return baseline


def write_baseline(project: Path, found: dict[str, list[int]], defs: dict[str, int]) -> None:
    single = [(key, scores[0]) for key, scores in found.items() if defs[key] == 1]
    exceptions = [
        {"file": key.split("::", 1)[0], "function": key.split("::", 1)[1],
         "complexity": score}
        for key, score in sorted(single, key=lambda kv: (-kv[1], kv[0]))
    ]
    path = project / BASELINE_NAME
    with open(path, "w") as fh:
        json.dump({"exceptions": exceptions}, fh, indent=2)
        fh.write("\n")
    print(f"Wrote {len(exceptions)} exception(s) to {path}")


def is_excluded(rel: str, excludes: list[str]) -> bool:
    """ruff's --exclude does not apply to explicitly named files, so the
    staged list is filtered here with the same semantics as the two sibling
    checkers: component, glob, or directory prefix."""
    posix = Path(rel).as_posix()
    for pat in excludes:
        pat = pat.rstrip("/")
        if (pat in Path(rel).parts or fnmatch.fnmatch(posix, pat)
                or fnmatch.fnmatch(posix, f"{pat}/*")):
            return True
    return False


def parent_complexities(project: Path, over_files: set[str]) -> dict[str, int]:
    """Worst C901 score per single-def name across the commit parents' versions.

    Only for the files that are actually over: materialize each parent's
    version of those files in a temp tree and run ruff once per parent there.
    """
    import ratchetlib

    scores: dict[str, int] = {}
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        for rel in over_files:
            for i, src in enumerate(ratchetlib.parent_sources(project, rel)):
                dest = tmp_path / f"p{i}" / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(src, encoding="utf-8")
        for parent_dir in sorted(p for p in tmp_path.iterdir() if p.is_dir()):
            found, defs = run_ruff(parent_dir, list(SKIP_DIRS), ["."])
            for key, values in found.items():
                if defs[key] == 1:
                    scores[key] = max(scores.get(key, 0), values[0])
    return scores


def git_names(project: Path, *args: str) -> list[str]:
    """The names git prints with NUL between them; exit 2 when git fails."""
    import ratchetlib

    result = ratchetlib._git(project, *args)
    if result.returncode != 0:
        print(f"ERROR: git {args[0]} failed: {result.stderr.strip()}", file=sys.stderr)
        raise SystemExit(2)
    return [name for name in result.stdout.split("\0") if name]


def export_index(project: Path, tmp: Path) -> tuple[Path, list[str]]:
    """Write the index's version of each staged Python file, of the baseline and of
    the config into ``tmp``; return the project's folder there and the Python files.

    Not staged_py_files(): it returns [] when git fails and drops names git quotes,
    and both would read as a pass here.
    """
    staged = [
        rel for rel in git_names(project, "diff", "--cached", "--relative", "--name-only",
                                 "-z", "--diff-filter=ACMRT")
        if rel.endswith(".py")
    ]
    config = git_names(project, "ls-files", "-z", "--", BASELINE_NAME, ":/*.toml")
    git_names(project, "checkout-index", f"--prefix={tmp}/", "--", *staged, *config)
    # git writes the path from the repo root, and the project can be a folder of it.
    prefix = git_names(project, "rev-parse", "--show-prefix")[0].rstrip("\n")
    return tmp / prefix, staged


def check_staged(project: Path) -> int:
    """Judge only staged files; block only what THIS commit makes worse."""
    with tempfile.TemporaryDirectory() as tmp:
        tree, staged = export_index(project, Path(tmp))
        baseline = load_baseline(tree)
        excludes = load_excludes(tree)
        staged = [rel for rel in staged if not is_excluded(rel, excludes)]
        if not staged:
            print("✓ No staged Python files to check for complexity")
            return 0
        found, defs = run_ruff(tree, excludes, staged)
    over = list(over_limit(found, defs, baseline))

    # "./": git show then reads the path from the project, which can be a folder of the repo.
    over_files = {"./" + key.split("::", 1)[0] for key, *_ in over}
    parent_scores = parent_complexities(project, over_files) if over_files else {}

    blocking: list[str] = []
    inherited: list[str] = []
    for key, score, bound in over:
        path, func = key.split("::", 1)
        line = f"  {path}: {func}() complexity {score} [{bound}]"
        if defs[key] == 1 and score <= parent_scores.get(key, 0):
            inherited.append(line)
        else:
            blocking.append(line)

    if blocking:
        print(f"\n=== Complexity Violations ({len(blocking)} BLOCKING, staged) ===")
        print("\n".join(blocking))
        print("\nThis commit makes the function more complex. Simplify or split it.")
    if inherited:
        print(f"\n=== Inherited debt ({len(inherited)} WARNING, staged) ===")
        print("\n".join(inherited))
        print(
            "\nOver the bound, but not made worse by this commit (merge or"
            " pre-existing).\nRe-record the baseline in this commit"
            " (--generate-baseline); CI stays red until you do."
        )
    if not blocking and not inherited:
        print("✓ Staged functions within the complexity limit")
    return 1 if blocking else 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Check cyclomatic complexity")
    parser.add_argument("--project", default=".", help="Project root directory")
    parser.add_argument("--staged", action="store_true",
                        help="Judge only git-staged files (pre-commit mode)")
    parser.add_argument("--generate-baseline", action="store_true",
                        help="Write current violations as the exceptions baseline. NOT safe in a tree other sessions are editing — it baselines whatever is dirty right now; hand-edit instead (see ratchetlib.py)")
    args = parser.parse_args()

    project = Path(args.project).resolve()

    if args.generate_baseline:
        write_baseline(project, *scan(project))
        return 0

    if args.staged:
        return check_staged(project)

    baseline = load_baseline(project)
    found, defs = scan(project)
    blocking = list(over_limit(found, defs, baseline))

    if blocking:
        print(f"\n=== Complexity Violations ({len(blocking)} blocking) ===")
        for key, score, limit in blocking:
            path, func = key.split("::", 1)
            print(f"  {path}: {func}() complexity {score} [{limit}] BLOCKING")

    stale = sorted(set(baseline) - set(found))
    if stale:
        print(f"\n{len(stale)} baselined function(s) no longer violate "
              f"(run --generate-baseline to shrink the baseline).")

    accepted = sum(defs.get(key) == 1 and found[key][0] <= bound
                   for key, bound in baseline.items())
    print(f"\nSummary: {len(blocking)} BLOCKING violation(s), "
          f"{accepted} accepted, limit={MAX_COMPLEXITY}")
    return 1 if blocking else 0


if __name__ == "__main__":
    sys.exit(main())
