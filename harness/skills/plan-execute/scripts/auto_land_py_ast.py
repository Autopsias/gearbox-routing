"""Strictly provably-additive-only Python AST guard for auto-land test files."""

from __future__ import annotations

import ast
from collections import Counter
from collections.abc import Callable, Sequence

_FORBIDDEN_NAME_TOKENS = ("xfail", "importorskip")
_OFF_ATTRIBUTES = frozenset({"__test__", "__unittest_skip__", "__unittest_expecting_failure__"})  # pytest obeys them
_FORBIDDEN_EXACT_NAMES = _OFF_ATTRIBUTES | {"pytestmark", "collect_ignore", "collect_ignore_glob", "Skipped", "add_marker"}
_FORBIDDEN_LOWER_NAMES = frozenset({"skip", "skipif", "skipunless", "skiptest", "expectedfailure"})
_FORBIDDEN_EXIT_CALLS = frozenset({
    "pytest.exit", "sys.exit", "os._exit", "exit", "quit",
    "builtins.exit", "builtins.quit",
})
_PARAMETRIZE_NAMES = frozenset({"pytest.mark.parametrize", "mark.parametrize", "parametrize"})
_NEW_FILE_SAFE_DECORATORS = frozenset({
    "pytest.mark.parametrize", "mark.parametrize", "parametrize",
    "pytest.mark.asyncio", "mark.asyncio",
    "pytest.mark.usefixtures", "mark.usefixtures",
    "pytest.fixture", "fixture",
    "staticmethod", "classmethod", "property",
    "unittest.mock.patch", "mock.patch", "patch",
    "unittest.mock.patch.object", "mock.patch.object", "patch.object",
    "unittest.mock.patch.dict", "mock.patch.dict", "patch.dict",
})
_HELPER_SAFE_DECORATORS = frozenset({
    "contextlib.contextmanager", "contextmanager",
    "contextlib.asynccontextmanager", "asynccontextmanager",
    "dataclasses.dataclass", "dataclass",
    "functools.wraps", "wraps",
    "functools.lru_cache", "lru_cache",
    "functools.cache", "cache",
    "typing.overload", "overload",
})
_CONDITIONAL_STMTS = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.With, ast.AsyncWith, ast.Try)


def _dotted_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _dotted_name(node.value)
        return f"{base}.{node.attr}" if base else node.attr
    return ""


def _import_aliases(tree: ast.AST) -> dict[str, str]:
    aliases: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                aliases[a.asname or a.name] = a.name
        elif isinstance(node, ast.ImportFrom) and node.module:
            for a in node.names:
                if a.name != "*":
                    aliases[a.asname or a.name] = f"{node.module}.{a.name}"
    return aliases


def _resolve_name(node: ast.AST, aliases: dict[str, str]) -> str:
    raw = _dotted_name(node)
    if not raw:
        return ""
    head, sep, tail = raw.partition(".")
    resolved = aliases.get(head, head)
    return f"{resolved}.{tail}" if sep else resolved


def _is_forbidden_ident(name: str) -> bool:
    if name in _FORBIDDEN_EXACT_NAMES:
        return True
    low = name.lower()
    return low in _FORBIDDEN_LOWER_NAMES or any(tok in low for tok in _FORBIDDEN_NAME_TOKENS)


def _check_import_alias(a: ast.alias) -> str | None:
    if a.name == "*" or _is_forbidden_ident(a.name) or (a.asname and _is_forbidden_ident(a.asname)):
        return f"forbidden import `{a.name}`"
    return None


def _check_import_node(sub: ast.Import | ast.ImportFrom) -> str | None:
    if isinstance(sub, ast.ImportFrom) and sub.module and _is_forbidden_ident(sub.module):
        return f"forbidden import from `{sub.module}`"
    for a in sub.names:
        if err := _check_import_alias(a):
            return err
    return None


def _names_off_attribute(node: ast.AST) -> str | None:
    """Every text field counts: a `def`, a class, a string, a keyword and an import alias can all set it."""
    found = {v for _, v in ast.iter_fields(node) if isinstance(v, str)} & _OFF_ATTRIBUTES
    return f"forbidden attribute name `{found.pop()}`" if found else None


def _node_has_forbidden_construct(node: ast.AST, aliases: dict[str, str]) -> str | None:
    for sub in ast.walk(node):
        if err := _names_off_attribute(sub):
            return err
        if isinstance(sub, ast.Name) and _is_forbidden_ident(sub.id):
            return f"skip/disable marker or forbidden identifier `{sub.id}`"
        if isinstance(sub, ast.Attribute):
            if _is_forbidden_ident(sub.attr):
                return f"skip/disable marker or forbidden attribute `.{sub.attr}`"
            if (resolved_attr := _resolve_name(sub, aliases)) in _FORBIDDEN_EXIT_CALLS:
                return f"forbidden exit reference `{resolved_attr}`"
        if isinstance(sub, ast.Call):
            resolved = _resolve_name(sub.func, aliases)
            if resolved in _FORBIDDEN_EXIT_CALLS:
                return f"forbidden exit call `{resolved}`"
            if any(_is_forbidden_ident(part) for part in resolved.split(".")):
                return f"skip/disable marker call `{resolved}`"
        if isinstance(sub, (ast.Import, ast.ImportFrom)):
            if err := _check_import_node(sub):
                return err
    return None


def _extract_kw_or_pos(call: ast.Call, pos: int, kw_name: str) -> ast.AST | None:
    if len(call.args) > pos:
        return call.args[pos]
    for kw in call.keywords:
        if kw.arg == kw_name:
            return kw.value
    return None


def _is_literal_safe_expr(node: ast.AST) -> bool:
    """True iff `node` is a side-effect-free literal expression with no calls or names."""
    if isinstance(node, ast.Constant):
        return True
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub, ast.Invert, ast.Not)):
        return _is_literal_safe_expr(node.operand)
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return all(_is_literal_safe_expr(e) for e in node.elts)
    if isinstance(node, ast.Dict):
        return all(
            k is not None and _is_literal_safe_expr(k) and _is_literal_safe_expr(v)
            for k, v in zip(node.keys, node.values)
        )
    return False


def _is_safe_type_expr(node: ast.AST) -> bool:
    """True iff `node` is a side-effect-free type/base expression (literals, names, attributes, subscripts, `|`)."""
    if isinstance(node, (ast.Constant, ast.Name)):
        return True
    if isinstance(node, ast.Attribute):
        return _is_safe_type_expr(node.value)
    if isinstance(node, ast.Subscript):
        return _is_safe_type_expr(node.value) and _is_safe_type_expr(node.slice)
    if isinstance(node, (ast.Tuple, ast.List)):
        return all(_is_safe_type_expr(e) for e in node.elts)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        return _is_safe_type_expr(node.left) and _is_safe_type_expr(node.right)
    if isinstance(node, ast.Slice):
        return all(p is None or _is_safe_type_expr(p) for p in (node.lower, node.upper, node.step))
    return False


def _is_safe_param_item(node: ast.AST, aliases: dict[str, str]) -> bool:
    if _is_literal_safe_expr(node):
        return True
    if isinstance(node, ast.Call) and _resolve_name(node.func, aliases) in ("pytest.param", "param"):
        if any(kw.arg is None or kw.arg == "marks" for kw in node.keywords):
            return False
        return (
            all(_is_literal_safe_expr(a) for a in node.args)
            and all(_is_literal_safe_expr(kw.value) for kw in node.keywords)
        )
    return False


def _is_clean_parametrize(dec: ast.AST, aliases: dict[str, str]) -> bool:
    if not isinstance(dec, ast.Call) or _resolve_name(dec.func, aliases) not in _PARAMETRIZE_NAMES:
        return False
    argnames = _extract_kw_or_pos(dec, 0, "argnames")
    argvalues = _extract_kw_or_pos(dec, 1, "argvalues")
    if argnames is None or not _is_literal_safe_expr(argnames):
        return False
    if not isinstance(argvalues, (ast.List, ast.Tuple)) or not argvalues.elts:
        return False
    if not all(_is_safe_param_item(elt, aliases) for elt in argvalues.elts):
        return False
    if any(not _is_literal_safe_expr(a) for a in dec.args[2:]):
        return False
    for kw in dec.keywords:
        if kw.arg is None or (kw.arg not in ("argnames", "argvalues") and not _is_literal_safe_expr(kw.value)):
            return False
    return _node_has_forbidden_construct(dec, aliases) is None


def _is_clean_planted(dec: ast.AST, aliases: dict[str, str]) -> bool:
    return (isinstance(dec, ast.Call)
            and _resolve_name(dec.func, aliases) in ("pytest.mark.planted", "mark.planted")
            and not dec.keywords and len(dec.args) == 3
            and all(isinstance(a, ast.Constant) and isinstance(a.value, str) for a in dec.args)
            and _node_has_forbidden_construct(dec, aliases) is None)


def _check_new_decorator(
    dec: ast.expr, aliases: dict[str, str], *, allow_new_file_extras: bool, allow_helper_extras: bool = False,
) -> str | None:
    if _is_clean_parametrize(dec, aliases) or _is_clean_planted(dec, aliases):
        return None
    if not allow_new_file_extras:
        return f"disallowed decorator `{_dotted_name(dec.func if isinstance(dec, ast.Call) else dec) or ast.dump(dec)[:40]}`"
    target = dec.func if isinstance(dec, ast.Call) else dec
    resolved = _resolve_name(target, aliases)
    allowed = (_NEW_FILE_SAFE_DECORATORS | _HELPER_SAFE_DECORATORS) if allow_helper_extras else _NEW_FILE_SAFE_DECORATORS
    if resolved not in allowed:
        return f"skip/disable marker or disallowed decorator `{resolved or ast.dump(dec)[:40]}`"
    if resolved in ("pytest.fixture", "fixture") and isinstance(dec, ast.Call):
        for kw in dec.keywords:
            if kw.arg == "params" and (not isinstance(kw.value, (ast.List, ast.Tuple)) or not kw.value.elts
                                       or not all(_is_safe_param_item(elt, aliases) for elt in kw.value.elts)):
                return "fixture with empty or non-literal params"
    if resolved in _PARAMETRIZE_NAMES:
        return "parametrize with empty, non-literal, or marked cases"
    return _node_has_forbidden_construct(dec, aliases)


def _check_fn_signature(fn: ast.FunctionDef | ast.AsyncFunctionDef, aliases: dict[str, str]) -> str | None:
    defaults: list[ast.expr] = [d for d in fn.args.defaults] + [d for d in fn.args.kw_defaults if d is not None]
    for d in defaults:
        if err := _node_has_forbidden_construct(d, aliases):
            return f"in `{fn.name}` default: {err}"
        if not _is_literal_safe_expr(d):
            return f"in `{fn.name}`: non-literal default expression"
    params = [*fn.args.posonlyargs, *fn.args.args, *fn.args.kwonlyargs, fn.args.vararg, fn.args.kwarg]
    annots = [a.annotation for a in params if a and a.annotation] + ([fn.returns] if fn.returns else [])
    for ann in annots:
        if err := _node_has_forbidden_construct(ann, aliases):
            return f"in `{fn.name}` annotation: {err}"
        if not _is_safe_type_expr(ann):
            return f"in `{fn.name}`: non-literal annotation expression"
    return None


def _check_class_header(cls: ast.ClassDef, aliases: dict[str, str]) -> str | None:
    for expr in list(cls.bases) + [kw.value for kw in cls.keywords]:
        if err := _node_has_forbidden_construct(expr, aliases):
            return f"in `{cls.name}` header: {err}"
        if not _is_safe_type_expr(expr):
            return f"in `{cls.name}`: non-literal class base/keyword expression"
    return None


def _check_clean_test_fn(
    fn: ast.FunctionDef | ast.AsyncFunctionDef, aliases: dict[str, str], *, allow_new_file_extras: bool = False,
) -> str | None:
    allow_helper = allow_new_file_extras and not fn.name.startswith("test")
    for dec in fn.decorator_list:
        if err := _check_new_decorator(
            dec, aliases, allow_new_file_extras=allow_new_file_extras, allow_helper_extras=allow_helper,
        ):
            return f"in `{fn.name}`: {err}"
    if err := _check_fn_signature(fn, aliases):
        return err
    for stmt in fn.body:
        if err := _node_has_forbidden_construct(stmt, aliases):
            return f"in `{fn.name}`: {err}"
    return None


def _check_clean_helper_fn(fn: ast.FunctionDef | ast.AsyncFunctionDef, aliases: dict[str, str]) -> str | None:
    if fn.decorator_list:
        return f"helper `{fn.name}` has decorator(s)"
    if err := _check_fn_signature(fn, aliases):
        return err
    for stmt in fn.body:
        if err := _node_has_forbidden_construct(stmt, aliases):
            return f"in helper `{fn.name}`: {err}"
    return None


def _is_docstring_stmt(stmt: ast.stmt) -> bool:
    return isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str)


def _check_clean_test_class(cls: ast.ClassDef, aliases: dict[str, str]) -> str | None:
    if cls.decorator_list:
        return f"new class `{cls.name}` has decorator(s)"
    if err := _check_class_header(cls, aliases):
        return err
    seen: set[str] = set()
    for stmt in cls.body:
        if _is_docstring_stmt(stmt):
            continue
        if not isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return f"new class `{cls.name}` contains disallowed statement `{type(stmt).__name__}`"
        if stmt.name in seen:
            return f"new class `{cls.name}` defines duplicate method `{stmt.name}`"
        seen.add(stmt.name)
        if stmt.name.startswith("test"):
            if err := _check_clean_test_fn(stmt, aliases):
                return f"in `{cls.name}`: {err}"
        elif stmt.name.startswith("_") and not stmt.name.startswith("__"):
            if err := _check_clean_helper_fn(stmt, aliases):
                return f"in `{cls.name}`: {err}"
        else:
            return f"new class `{cls.name}` contains disallowed method `{stmt.name}`"
    return None


def _collect_old_names(tree: ast.Module) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Import):
            for a in node.names:
                names.add((a.asname or a.name).split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            for a in node.names:
                if a.name != "*":
                    names.add(a.asname or a.name)
    return names


def _class_header_equal(old_cls: ast.ClassDef, new_cls: ast.ClassDef) -> bool:
    if old_cls.name != new_cls.name:
        return False
    return (
        [ast.dump(b) for b in old_cls.bases] == [ast.dump(b) for b in new_cls.bases]
        and [ast.dump(k) for k in old_cls.keywords] == [ast.dump(k) for k in new_cls.keywords]
        and [ast.dump(d) for d in old_cls.decorator_list] == [ast.dump(d) for d in new_cls.decorator_list]
    )


def _class_is_strictly_additive(old_cls: ast.ClassDef, new_cls: ast.ClassDef, aliases: dict[str, str]) -> bool:
    if not old_cls.name.startswith("Test") or not _class_header_equal(old_cls, new_cls):
        return False
    if len(new_cls.body) < len(old_cls.body):
        return False
    if any(ast.dump(a) != ast.dump(b) for a, b in zip(old_cls.body, new_cls.body)):
        return False
    existing_names = {
        s.name for s in old_cls.body if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    }
    for stmt in new_cls.body[len(old_cls.body):]:
        if not isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) or not stmt.name.startswith("test"):
            return False
        if stmt.name in existing_names:
            return False
        if _check_clean_test_fn(stmt, aliases) is not None:
            return False
        existing_names.add(stmt.name)
    return True


def _check_added_import(stmt: ast.Import | ast.ImportFrom, blocked_names: set[str], aliases: dict[str, str]) -> str | None:
    if err := _node_has_forbidden_construct(stmt, aliases):
        return err
    for a in stmt.names:
        bound = (a.asname or a.name).split(".")[0] if isinstance(stmt, ast.Import) else (a.asname or a.name)
        if bound in blocked_names:
            return f"import shadows existing name `{bound}`"
        blocked_names.add(bound)
    return None


def _check_added_top_stmt(stmt: ast.stmt, blocked_names: set[str], aliases: dict[str, str]) -> str | None:
    if isinstance(stmt, (ast.Import, ast.ImportFrom)):
        return _check_added_import(stmt, blocked_names, aliases)
    if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
        if stmt.name in blocked_names:
            return f"shadows existing or duplicate name `{stmt.name}`"
        blocked_names.add(stmt.name)
        if stmt.name.startswith("test"):
            return _check_clean_test_fn(stmt, aliases)
        if stmt.name.startswith("_") and not stmt.name.startswith("__"):
            return _check_clean_helper_fn(stmt, aliases)
        return f"disallowed top-level function `{stmt.name}`"
    if isinstance(stmt, ast.ClassDef) and stmt.name.startswith("Test"):
        if stmt.name in blocked_names:
            return f"shadows existing or duplicate class `{stmt.name}`"
        blocked_names.add(stmt.name)
        return _check_clean_test_class(stmt, aliases)
    return f"disallowed top-level statement `{type(stmt).__name__}`"


def _check_conditional_stmt(stmt: ast.stmt, aliases: dict[str, str]) -> str | None:
    if err := _node_has_forbidden_construct(stmt, aliases):
        return err
    branches = [b for attr in ("body", "orelse", "finalbody") if isinstance(b := getattr(stmt, attr, None), list)]
    if isinstance(stmt, ast.Try):
        branches.extend(h.body for h in stmt.handlers)
    for branch in branches:
        if err := _check_new_py_body(branch, aliases, in_conditional=True):
            return err
    return None


def _check_new_py_stmt(stmt: ast.stmt, aliases: dict[str, str], *, in_conditional: bool) -> str | None:
    if err := _names_off_attribute(stmt):
        return err
    if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
        if in_conditional and stmt.name.startswith("test"):
            return f"conditional test definition `{stmt.name}`"
        return _check_clean_test_fn(stmt, aliases, allow_new_file_extras=True) or _check_new_py_body(
            stmt.body, aliases, in_conditional=True,
        )
    if isinstance(stmt, ast.ClassDef):
        if in_conditional and stmt.name.startswith("Test"):
            return f"conditional test class `{stmt.name}`"
        if err := _check_class_header(stmt, aliases):
            return err
        allow_helper = not stmt.name.startswith("Test")
        for dec in stmt.decorator_list:
            if err := _check_new_decorator(dec, aliases, allow_new_file_extras=True, allow_helper_extras=allow_helper):
                return f"in `{stmt.name}`: {err}"
        return _check_new_py_body(stmt.body, aliases, in_conditional=in_conditional)
    if isinstance(stmt, _CONDITIONAL_STMTS):
        return _check_conditional_stmt(stmt, aliases)
    return _node_has_forbidden_construct(stmt, aliases)


def _check_new_py_body(body: Sequence[ast.stmt], aliases: dict[str, str], *, in_conditional: bool = False) -> str | None:
    return _all_errors(body, lambda s: _check_new_py_stmt(s, aliases, in_conditional=in_conditional)) or None


def _all_errors(stmts: Sequence[ast.stmt], check: Callable[[ast.stmt], str | None]) -> str:
    return "; ".join(err for stmt in stmts if (err := check(stmt)))     # one land attempt names every finding


def _count_test_fns(tree: ast.AST) -> int:
    return sum(
        1 for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_")
    )


def check_planned_py_test_file(old_src: str, new_src: str, path: str) -> str | None:
    """Allow edits to a test file explicitly declared in the plan's touches, while still blocking
    skip/xfail/disable constructs and any drop in test function count."""
    try:
        new_tree = ast.parse(new_src)
        old_tree = ast.parse(old_src) if old_src else None
    except SyntaxError as exc:
        return f"refused: syntax error in test file {path}: {exc}"
    aliases = _import_aliases(new_tree)
    old_counts = Counter(ast.dump(s) for s in old_tree.body) if old_tree is not None else Counter()
    changed_body: list[ast.stmt] = []
    for stmt in new_tree.body:
        if old_counts[d := ast.dump(stmt)] > 0:
            old_counts[d] -= 1
        else:
            changed_body.append(stmt)
    if err := _check_new_py_body(changed_body, aliases):
        return f"refused: declared test file {path} contains {err}"
    if old_tree is not None:
        old_n, new_n = _count_test_fns(old_tree), _count_test_fns(new_tree)
        if new_n < old_n:
            return f"refused: reduces test function count in declared test file {path} ({old_n} -> {new_n})"
    return None


def check_py_test_file(old_src: str, new_src: str, path: str) -> str | None:
    """Verify a Python test file diff is strictly provably additive (or clean if newly added)."""
    try:
        new_tree = ast.parse(new_src)
        old_tree = ast.parse(old_src) if old_src else None
    except SyntaxError as exc:
        return f"refused: syntax error in test file {path}: {exc}"
    aliases = _import_aliases(new_tree)
    if old_tree is None:
        if err := _check_new_py_body(new_tree.body, aliases):
            return f"refused: new test file {path} contains {err}"
        return None
    new_body = new_tree.body
    added: list[ast.stmt] = []
    ni = 0
    for old_stmt in old_tree.body:
        old_dump = ast.dump(old_stmt)
        matched = False
        while ni < len(new_body):
            cand = new_body[ni]
            ni += 1
            if ast.dump(cand) == old_dump:
                matched = True
                break
            if isinstance(old_stmt, ast.ClassDef) and isinstance(cand, ast.ClassDef):
                if _class_is_strictly_additive(old_stmt, cand, aliases):
                    matched = True
                    break
            added.append(cand)
        if not matched:
            return f"refused: deletes or modifies existing test/statement in {path}"
    added.extend(new_body[ni:])
    blocked_names = _collect_old_names(old_tree)
    if err := _all_errors(added, lambda s: _check_added_top_stmt(s, blocked_names, aliases)):
        return f"refused: non-additive change in existing test file {path}: {err}"
    return None
