"""The ast rule behind test_safe_json_adoption.py: a row loop must count what it skips.

A handler for a parse error inside a loop that skips the row (``continue``, or ``pass`` when
nothing later in the loop uses what the ``try`` set) must also change a counter or a list, or
call a report function, in that handler. A handler that sets a fallback and goes on to use
the row is correct.

Known limits: ``contextlib.suppress``, a counter written as ``n = n + 1``, a handler that
returns, a parser called inside a helper under ``except Exception``, and a report function
with a name outside REPORTS are not seen. Loops of any kind count as row loops.
"""
import ast
import collections
import os
import subprocess

PARSE_ERRORS = {"ValueError", "JSONDecodeError", "json.JSONDecodeError", "UnicodeDecodeError"}
BROAD = {"", "Exception", "BaseException"}
REPORTS = {"print", "append", "add", "update", "extend", "write", "warn", "warning", "error", "exception", "report"}
LOOPS = (ast.For, ast.AsyncFor, ast.While)
SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)


def _walk(nodes):
    """Every node below ``nodes``, not into a nested loop or function."""
    for node in nodes:
        yield node
        if not isinstance(node, LOOPS + SCOPES):
            yield from _walk(ast.iter_child_nodes(node))


def _parse_handler(handler, body):
    kind = handler.type
    names = {ast.unparse(n) for n in (kind.elts if isinstance(kind, ast.Tuple) else [kind])} if kind else {""}
    if names & PARSE_ERRORS:
        return True
    return bool(names & BROAD) and any(
        isinstance(n, ast.Call) and ast.unparse(n.func).split(".")[-1] in ("load", "loads") for n in _walk(body))


def _reports(handler):
    for node in (n for stmt in handler.body for n in ast.walk(stmt)):
        if isinstance(node, (ast.AugAssign, ast.Raise)):
            return True
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Subscript) for t in node.targets):
            return True
        if isinstance(node, ast.Call) and ast.unparse(node.func).split(".")[-1].lstrip("_") in REPORTS:
            return True
    return False


def _skips(handler, attempt, rest):
    if any(isinstance(n, ast.Continue) for n in _walk(handler.body)):
        return True
    if not all(isinstance(n, ast.Pass) for n in handler.body):
        return False
    made = {n.id for n in _walk(attempt.body) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
    return not any(isinstance(n, ast.Name) and n.id in made for stmt in rest for n in ast.walk(stmt))


def _tries(block, after=()):
    """(try, the statements that run after it in the same loop pass)."""
    for i, stmt in enumerate(block):
        rest = list(block[i + 1:]) + list(after)
        if isinstance(stmt, LOOPS + SCOPES):
            continue
        if isinstance(stmt, ast.Try):
            yield stmt, rest
        for name in ("body", "orelse", "finalbody"):
            yield from _tries(getattr(stmt, name, []), rest)
        for handler in getattr(stmt, "handlers", []):
            yield from _tries(handler.body, rest)


def silent_handlers(source):
    """Counter of (enclosing function, handler text) for each silent skip in ``source``."""
    found = collections.Counter()

    def visit(node, where):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            where = node.name
        if isinstance(node, LOOPS):
            for attempt, rest in _tries(node.body):
                for handler in attempt.handlers:
                    if (_parse_handler(handler, attempt.body) and _skips(handler, attempt, rest)
                            and not _reports(handler)):
                        found[(where, ast.unparse(handler))] += 1
        for child in ast.iter_child_nodes(node):
            visit(child, where)

    visit(ast.parse(source), "<module>")
    return found


def scan(root):
    """{(file, function, handler): count} over the tracked non-test Python files of ``root``."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    listed = subprocess.run(["git", "-C", str(root), "ls-files", "-z", "--", "*.py", ":(exclude)_plans"],
                            env=env, capture_output=True, text=True, check=True).stdout.split("\0")
    found = {}
    for rel in filter(None, listed):
        name = os.path.basename(rel)
        path = os.path.join(root, rel)
        if name.startswith("test_") or name == "conftest.py" or not os.path.isfile(path):
            continue
        with open(path, encoding="utf-8") as handle:
            for (where, text), count in silent_handlers(handle.read()).items():
                found[(rel, where, text)] = count
    return found


def problems(found, listed):
    """What is new or higher than the list allows, and which entries are no longer needed."""
    out = []
    for key in sorted(set(found) | set(listed)):
        have, allowed = found.get(key, 0), listed.get(key, 0)
        where = f"{key[0]} in {key[1]}: {key[2]!r}"
        if have > allowed:
            out.append(f"new silent skip ({have}, listed {allowed}) {where}: count the row or report it")
        elif have < allowed:
            out.append(f"stale entry (listed {allowed}, found {have}) {where}: lower or remove it")
    return out
