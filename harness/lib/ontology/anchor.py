"""Find an enum's current line by name when its saved canonical_source line moved."""
from __future__ import annotations

import ast
import re

_SQL_TABLE_LINE_RE = re.compile(
    r"^\s*(?:CREATE\s+(?:TEMP(?:ORARY)?\s+)?TABLE|ALTER\s+TABLE)\s+(?:IF\s+NOT\s+EXISTS\s+)?[\"`\[]?(\w+)",
    re.IGNORECASE,
)


def _norm(name: str) -> str:
    return name.replace("_", "").lower()


def _python_line(text: str, ename: str) -> int | None:
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return None
    want = _norm(ename)
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and _norm(node.name) == want:
            return node.lineno
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(t, ast.Name) and _norm(t.id) == want for t in targets):
                return node.lineno
    return None


def _sql_line(text: str, ename: str) -> int | None:
    best: tuple[int, int] | None = None
    for idx, line in enumerate(text.splitlines(), start=1):
        if (m := _SQL_TABLE_LINE_RE.match(line)) is None:
            continue
        table = m.group(1).lower().removesuffix("_new")
        if ename.lower().startswith(f"{table}_") and (best is None or len(table) > best[0]):
            best = (len(table), idx)
    return best[1] if best else None


def find_enum_line(text: str, path: str, ename: str) -> int | None:
    """Return the line that defines enum ename in text: a Python class or assignment, or a SQL table statement."""
    # A .py migration can hold the SQL CHECK as a string, so fall back to the table search.
    return (_python_line(text, ename) if path.endswith(".py") else None) or _sql_line(text, ename)
