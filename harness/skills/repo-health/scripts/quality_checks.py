#!/usr/bin/env python3
"""The two size gates the collector measures itself: file length and function length.

Split out of health.py so that file stays under the house 500-LOC limit — it sat
at exactly 500, so even a one-line repair tripped the ratchet. The grouping is
real and not arbitrary: both functions here answer "is this repo's OWN source
inside its size bounds", both read the same exclude list, and nothing else in the
collector measures a length.

health.py imports both check functions and calls them from `collect`. It does NOT
re-export SRC_EXT — unlike card.py's names, nothing outside this module ever
reached that constant through `health.<name>`, so moving it is not a facade
question. `JUNK_DIRS` went the other way, down into common.py, because
hyg.tracked-junk needs the same five names and two hand-written copies drift.

Imports common only; health.py imports this, never the other way round.
"""
import ast
from pathlib import Path

from common import (JUNK_DIRS, check, excluded, parse_json, quality_config,
                    quality_excludes, read_or_none, typed, typed_items, unmeasured)

SRC_EXT = {".py", ".ts", ".tsx", ".js", ".jsx"}

# The house ratchet's default limits (scripts/quality/check_file_sizes.py,
# check_function_lengths.py). A repo that sets its own limits in
# [tool.claude-quality] is judged by them, as its commit gate judges it, and the
# title names the limit in force. Its committed exception lists are read too: a
# size the repo accepted on purpose does not warn, a new or grown one does. The
# JSON is read here, not imported, because most repos have no scripts/quality/.
FILE_LIMIT = 500
TEST_FILE_LIMIT = 800
FUNC_LIMIT = 100


def _limit(repo, table, default):
    """The repo's own `limit` in [tool.claude-quality.<table>], else the house default."""
    own = typed(quality_config(repo).get(table), dict, {}).get("limit")
    return own if type(own) is int and own > 0 else default


def is_test_file(rel):
    """The house ratchet's own test-file rule (check_file_sizes.is_test_file)."""
    parts, name = Path(rel).parts, Path(rel).name
    return (any(p in ("tests", "test") for p in parts)
            or name.startswith("test_") or name.endswith("_test.py"))


def complexity_command(repo, ratchet_dir):
    """The cq.complexity instruction: the repo's own checker knows its accepted list."""
    if not (repo / ratchet_dir / "check_complexity.py").exists():
        return "run: ruff check --select C901 ."
    return (f"run: python3 {ratchet_dir}/check_complexity.py — exit 0 = pass; "
            "exit 1 = fail, name the BLOCKING functions; any other exit = not "
            "measured, leave the row pending")


def _exceptions(repo, name, want):
    """(the list's entries, note) — a list that cannot be used accepts nothing."""
    text = read_or_none(repo, name)
    if text is None:
        return want(), f"; {name} is missing or unreadable"
    found = typed((parse_json(text) or {}).get("exceptions"), want, None)
    if found is None:
        return want(), f"; {name} is not a usable exception list"
    return typed_items(list(found.values()) if want is dict else found), ""


def _summary(accepted, stale, note):
    above = f", {stale} listed above present size" if stale else ""
    return f" — {accepted} accepted{above}{note}"


def cq_file_size(repo, files):
    """Source files over the house line limit — over the files really READ.

    The scope is computed ONCE, before anything is measured, and the verdict is
    gated on that same list (`measured=ours`). It used to be gated on nothing at
    all: `files` went in, every candidate could be filtered out inside the loop,
    and the check still reported "no oversized source files" having opened zero
    of them — a repo whose only tracked .py sits under build/ read a confident
    pass. A file in scope that will not open is a file this check did NOT
    measure, so it is counted and named rather than `continue`d past.
    """
    excl = JUNK_DIRS + quality_excludes(repo)
    limit = _limit(repo, "file-size", FILE_LIMIT)
    test_limit = _limit(repo, "test-file-size", TEST_FILE_LIMIT)
    ours = [f for f in files if Path(f).suffix in SRC_EXT and not excluded(f, excl)]
    entries, note = _exceptions(repo, ".file-size-exceptions", list)
    listed = {e["file"]: e["loc"] for e in entries
              if isinstance(e.get("file"), str) and isinstance(e.get("loc"), int)}
    big, unread, accepted = [], [], 0
    stale = sum(f not in files for f in listed)
    for f in ours:
        try:
            n = len((repo / f).read_text(errors="replace").splitlines())
        except OSError:
            unread.append(f)
            continue
        stale += listed.get(f, 0) > n
        test = is_test_file(f)
        if n <= (test_limit if test else limit):
            continue
        if n <= listed.get(f, 0):
            accepted += 1
        else:
            big.append(f"{f} ({n}, test limit {test_limit})" if test
                       else f"{f} ({n})")
    return unmeasured(
        check("cq.file-size", "code_quality", "advisory",
              f"Source files under {limit} lines (tests {test_limit})",
              "warn" if big else "pass",
              ((f"over {limit} lines: " + ", ".join(big[:8])
               + ("…" if len(big) > 8 else "")) if big
              else "no oversized source files")
              + _summary(accepted, stale, note),
              "split with /code-quality --fix (safe-refactor agents)" if big else "",
              measured=ours,
              nothing="no first-party source file was in scope to measure — "
                      "every tracked .py/.ts/.js is build output or inside the "
                      "repo's own excludes"),
        len(ours) - len(unread), unread,
        f" ({len(unread)} file(s) could not be read and were NOT measured: "
        + ", ".join(sorted(unread)[:3]) + ")")


def _function_sizes(tree):
    """{name: line counts, largest first} for every function in one file."""
    found = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            found.setdefault(node.name, []).append(
                node.end_lineno - node.lineno + 1)
    for sizes in found.values():
        sizes.sort(reverse=True)
    return found


def _judge_functions(f, found, listed, limit):
    """(too long, accepted count, stale entry count) for one file's functions."""
    long, accepted, stale = [], 0, 0
    for (path, name), allowed in listed.items():
        if path == f:
            real = found.get(name, [])
            stale += sum(i >= len(real) or want > real[i]
                         for i, want in enumerate(allowed))
    # One entry accepts one function: each is used up, largest first.
    for name, sizes in found.items():
        left = list(listed.get((f, name), []))
        for n in sizes:
            if n <= limit:
                continue
            if left and n <= left[0]:
                left.pop(0)
                accepted += 1
            else:
                long.append(f"{f}:{name}() ({n})")
    return long, accepted, stale


def cq_function_length(repo, shape):
    """Functions longer than the house limit — the one size bound never emitted.

    repo-health emitted cq.file-size, cq.complexity, cq.lint, cq.slop and
    cq.ratchet, and function length only ever reached the scorecard folded inside
    cq.ratchet's combined advisory — which is `na` on every repo with no
    scripts/quality/ of its own. By this skill's own rule a check that is never
    emitted can never fail, so it got its own id and its own fix route.

    `na` without Python rather than a bare `pass`, and for the same reason: `ast`
    reads Python only, so a TypeScript repo with a 300-line function would
    otherwise read "pass — no function over 100 lines", which is a check
    reporting health it never measured.

    That gate reads the list the loop ACTUALLY walks. It used to read shape["py"]
    while the loop then dropped every junk-dir path, so a repo whose only tracked
    .py lived under build/ or .venv/ parsed ZERO files and still reported "no
    function over 100 lines" (found by review). Scope is decided once,
    up front, and `measured=ours` is what common.check() refuses a verdict over.
    """
    ours = [f for f in shape["py"] if not excluded(f, JUNK_DIRS)]
    limit = _limit(repo, "function-length", FUNC_LIMIT)
    entries, note = _exceptions(repo, ".function-length-exceptions", dict)
    listed = {}
    for e in entries:
        if (isinstance(e.get("file"), str) and isinstance(e.get("name"), str)
                and isinstance(e.get("lines"), int)):
            listed.setdefault((e["file"], e["name"]), []).append(e["lines"])
    for sizes in listed.values():
        sizes.sort(reverse=True)
    long, unread, accepted = [], [], 0
    stale = sum(len(v) for (f, _), v in listed.items() if f not in shape["py"])
    for f in ours:
        try:
            tree = ast.parse((repo / f).read_text(errors="replace"), filename=f)
        except (OSError, SyntaxError, ValueError):
            # A file that does not parse is cq.lint's finding, not this one — but
            # it is a file this check did NOT measure, and saying "no function
            # over 100 lines" over a tree it could not read is the exact lie this
            # skill exists to catch. So it is counted and named. Caught live in
            # this check's own end-to-end run, on a fixture that was accidentally
            # invalid Python: the scorecard read a confident `pass`.
            unread.append(f)
            continue
        over, kept, old = _judge_functions(f, _function_sizes(tree), listed, limit)
        long += over
        accepted += kept
        stale += old
    # Both shared guards, in order: `measured=` refuses a verdict over an empty
    # scope, then unmeasured() appends the unparsed files to WHICHEVER detail was
    # produced and stops a clean reading standing as `pass`. The note used to be
    # built by hand on the no-findings branch only, so one long function hid the
    # fact that another file had never been read.
    return unmeasured(
        check("cq.function-length", "code_quality", "advisory",
              f"Functions under {limit} lines",
              "warn" if long else "pass",
              ((f"over {limit} lines: " + ", ".join(sorted(long)[:8])
               + ("…" if len(long) > 8 else "")) if long
              else f"no function over {limit} lines")
              + _summary(accepted, stale, note),
              "extract helpers with /code-quality --fix --focus=function-length "
              "(safe-refactor agents)" if long else "",
              measured=ours,
              nothing="no first-party .py files tracked (outside the repo's own "
                      "excludes and its build output) — function length is read "
                      "from the Python AST"),
        len(ours) - len(unread), unread,
        f" ({len(unread)} file(s) did not parse and were NOT measured: "
        + ", ".join(sorted(unread)[:3]) + " — see cq.lint)")
