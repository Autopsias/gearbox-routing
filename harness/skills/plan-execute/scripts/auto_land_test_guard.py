"""Fail-closed, strictly provably-additive test-diff guard for auto-land."""

from __future__ import annotations

import ast
from pathlib import Path
import re
import subprocess

from auto_land_py_ast import _import_aliases, _node_has_forbidden_construct, check_planned_py_test_file, check_py_test_file
import safe_json as sj
from worktree import git

_TEST_DIR_NAMES = frozenset({"test", "tests", "spec", "specs", "__tests__", "__specs__"})
_TEST_CONFIG_EXACT = frozenset({
    "pytest.ini", ".pytest.ini", "pytest.toml", ".pytest.toml", "tox.ini", "setup.cfg", "conftest.py",
    ".rspec", "makefile", "gnumakefile",
})
_TEST_CONFIG_RE = re.compile(
    r"^(?:vitest\.(?:config|workspace)\.|vite\.config\.|jest\.config\.|phpunit\.xml(?:\.|$)"
    r"|karma\.conf\.|playwright\.config\.|cypress\.config\.|\.mocharc(?:\.|$)|ava\.config\.)",
    re.IGNORECASE,
)
_PYPROJECT_PYTEST_RE = re.compile(r"\[tool\.pytest|\bpytest\b|\baddopts\b", re.IGNORECASE)
_JS_SUFFIXES = {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts"}
_EMPTYING_METHODS = {"clear", "pop", "popitem", "remove", "discard", "difference_update", "intersection_update"}
_PKG_TEST_SCRIPT_RE = re.compile(
    r"(?:^|[:_.-])(?:pre|post)?(?:test|tests|spec|specs|jest|vitest|cypress|playwright|mocha|ava|karma)(?:$|[:_.-])",
    re.IGNORECASE,
)
_PKG_TEST_TOP_KEYS = frozenset({"jest", "vitest", "ava", "mocha", "nyc", "c8", "tap"})

_CODE_EXTS = frozenset({
    ".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts", ".go", ".rb",
    ".java", ".kt", ".kts", ".cs", ".swift", ".php", ".ex", ".exs", ".rs",
    ".c", ".cc", ".cpp", ".h", ".hpp", ".sh", ".bash", ".bats", ".ps1", ".dart", ".scala",
})
_TEST_STEM_CI_RE = re.compile(r"^(?:test|tests|spec|specs)(?:$|[._-])|[._-](?:test|tests|spec|specs)$", re.IGNORECASE)
_TEST_CAMEL_RE = re.compile(r"^(?:Test|Spec)[A-Z]|(?:[a-z0-9]|[A-Z]{2,})(?:Test|Tests|Spec|Specs)$")

_NON_PY_FORBIDDEN_RE = re.compile(
    r"/\*|\*/|//\s*(?:go:build|\+build)\b"
    r"|skip|ignore|fixme|disabled|pending"
    r"|\b(?:xit|xdescribe|xtest|xcontext|xspecify|fdescribe|fit)\b"
    r"|\.\s*(?:only|todo|fails)\b"
    r"|\b(?:assumeTrue|assumeFalse)\b"
    r"|#\[\s*cfg\s*\("
    r"|\bif\s*\(?\s*false\b"
    r"|\bif\s*\(\s*0\s*\)"
    r"|\bexit\b"
    r"|^\s*=(?:begin|end)\b"
    r"|^\s*#\s*if\s+0\b",
    re.IGNORECASE,
)


def _is_test_config_file(path: str) -> bool:
    name_l = Path(path).name.lower()
    return name_l in _TEST_CONFIG_EXACT or bool(_TEST_CONFIG_RE.search(name_l))


def _is_pyproject_toml(path: str) -> bool:
    return Path(path).name.lower() == "pyproject.toml"


def _is_package_json(path: str) -> bool:
    return Path(path).name.lower() == "package.json"


def _is_test_or_config_file(path: str) -> bool:
    if _is_test_config_file(path):
        return True
    p = Path(path)
    folders = {part.lower() for part in p.parts[:-1]}
    if p.parts[0].lower() == "docs" and p.suffix.lower() not in _JS_SUFFIXES:
        folders -= {"spec", "specs"}              # a specification; pytest finds a test by its file name
    if any(part in _TEST_DIR_NAMES for part in folders):
        return True
    suffix = p.suffix.lower()
    if suffix == ".bats":
        return True
    if suffix not in _CODE_EXTS:
        return False
    if _TEST_STEM_CI_RE.search(p.stem) or _TEST_CAMEL_RE.search(p.stem):
        return True
    name_l = p.name.lower()
    return any(tok in name_l for tok in (".test.", ".tests.", ".spec.", ".specs.", ".cy."))


def _is_test_or_conftest_file(path: str) -> bool:
    return _is_test_or_config_file(path)


def _is_test_file(path: str) -> bool:
    return _is_test_or_config_file(path)


def _is_python_file(path: str) -> bool:
    return Path(path).suffix.lower() == ".py"


def _extract_pyproject_pytest_lines(src: str) -> list[str]:
    in_pytest = False
    out: list[str] = []
    for raw in src.splitlines():
        s = raw.strip()
        if s.startswith("["):
            low = s.lower()
            in_pytest = low.startswith(("[tool.pytest", "[[tool.pytest"))
        if in_pytest or _PYPROJECT_PYTEST_RE.search(s):
            out.append(s)
    return out


def _check_pyproject_toml(old_src: str, new_src: str, path: str) -> str | None:
    if _extract_pyproject_pytest_lines(old_src) != _extract_pyproject_pytest_lines(new_src):
        return f"refused: test config / conftest modified: {path}"
    return None


def _extract_package_json_test_config(src: str) -> dict[str, object] | None:
    if not src.strip():
        return {}
    data = sj.load_dict(src)
    if data is None:
        return None
    out: dict[str, object] = {}
    scripts = data.get("scripts")
    if isinstance(scripts, dict):
        test_scripts = {k: v for k, v in scripts.items() if isinstance(k, str) and _PKG_TEST_SCRIPT_RE.search(k)}
        if test_scripts:
            out["scripts"] = test_scripts
    elif "scripts" in data:
        out["scripts"] = scripts
    for key in _PKG_TEST_TOP_KEYS:
        if key in data:
            out[key] = data[key]
    return out


def _check_package_json(old_src: str, new_src: str, path: str) -> str | None:
    old_cfg = _extract_package_json_test_config(old_src)
    new_cfg = _extract_package_json_test_config(new_src)
    if old_cfg is None or new_cfg is None:
        return f"refused: unreadable test config: {path}"
    if old_cfg != new_cfg:
        return f"refused: test config / scripts modified: {path}"
    return None


def _path_declared(path: str, declared: set[str] | None) -> bool:
    if not declared:
        return False
    norm = path.lstrip("./")
    for raw in declared:
        d = raw.lstrip("./").rstrip("/")
        if d and (norm == d or norm.startswith(d + "/")):
            return True
    return False


def _check_non_py_test_file(old_src: str, new_src: str, path: str, *, planned: bool = False) -> str | None:
    if old_src and old_src != new_src and not planned:
        return f"refused: existing non-Python test file modified: {path}"
    if old_src and not planned:
        return None
    old_lines = set(old_src.splitlines()) if old_src else set()
    added_lines = [ln for ln in new_src.splitlines() if ln not in old_lines]
    bad_added = [ln.strip()[:80] for ln in added_lines if _NON_PY_FORBIDDEN_RE.search(ln)]
    if bad_added:
        return f"refused: diff adds disallowed/skip/disable construct in {path}: {bad_added[:3]}"
    return None


class _ComputedValues(ast.NodeTransformer):
    """Put a literal where a NEW test file computes its cases or defaults: it has no older test to weaken.

    Only cases that are provably not empty and carry no marks change. All others stay, so the checks refuse them.
    """

    def __init__(self, tree: ast.Module) -> None:
        self.tree, self.aliases = tree, _import_aliases(tree)

    def _added(self, name: str) -> list[ast.expr]:
        return [s.value for s in self.tree.body if isinstance(s, ast.AugAssign) and isinstance(s.op, ast.Add)
                and ast.unparse(s.target) == name]

    def _bound_once(self, name: str) -> ast.expr | None:
        """The value of a module constant that nothing binds again or empties; `+=` can only add."""
        values = [s.value for s in self.tree.body if isinstance(s, ast.Assign)
                  and any(ast.unparse(t) == name for t in s.targets)]
        bound = 0
        for stmt in self.tree.body:                # any other use at import time could empty it
            if not isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) and any(
                isinstance(n, ast.Name) and n.id == name and isinstance(n.ctx, ast.Load) for n in ast.walk(stmt)
            ):
                return None
        for n in ast.walk(self.tree):
            if name in (getattr(n, "name", None), getattr(n, "asname", None), getattr(n, "rest", None)):
                return None                        # an import, a function, a class or a match binds it
            if isinstance(n, ast.Name):
                bound += n.id == name and not isinstance(n.ctx, ast.Load)
            elif isinstance(n, ast.Attribute) and n.attr in _EMPTYING_METHODS and ast.unparse(n.value) == name:
                return None
            elif isinstance(n, ast.Subscript) and not isinstance(n.ctx, ast.Load) and ast.unparse(n.value) == name:
                return None
        return values[0] if len(values) == 1 and bound == 1 + len(self._added(name)) else None

    def _refused(self, node: ast.expr) -> bool:
        late = {k for n in ast.walk(node) if isinstance(n, ast.Lambda) for k in ast.walk(n)}      # runs in the test
        marked = any(isinstance(n, ast.keyword) and n.arg in (None, "marks") and n not in late for n in ast.walk(node))
        return marked or _node_has_forbidden_construct(node, self.aliases) is not None

    def _cases(self, node: ast.expr) -> ast.expr:
        value, added = (self._bound_once(node.id), self._added(node.id)) if isinstance(node, ast.Name) else (node, [])
        if isinstance(value, ast.Dict):
            filled = any(k is not None for k in value.keys)
        else:
            filled = isinstance(value, (ast.List, ast.Tuple, ast.Set)) and any(
                not isinstance(e, ast.Starred) for e in value.elts)
        if value is None or not filled or any(self._refused(v) for v in [value, *added]):
            return node
        return ast.List([ast.Constant(0)], ast.Load())

    def _plain(self, node: ast.expr) -> ast.expr:
        return node if self._refused(node) else ast.Constant(None)

    def _literals_in(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> ast.AST:
        self.generic_visit(node)
        node.args.defaults = [self._plain(d) for d in node.args.defaults]
        node.args.kw_defaults = [d and self._plain(d) for d in node.args.kw_defaults]
        for dec in node.decorator_list:
            if isinstance(dec, ast.Call) and ast.unparse(dec.func).endswith("parametrize"):
                dec.args[1:2] = [self._cases(a) for a in dec.args[1:2]]
                for kw in dec.keywords:
                    if kw.arg == "argvalues":
                        kw.value = self._cases(kw.value)
                    elif kw.arg == "ids":
                        kw.value = self._plain(kw.value)
        return node

    def visit_FunctionDef(self, node: ast.FunctionDef) -> ast.AST:
        return self._literals_in(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> ast.AST:
        return self._literals_in(node)


def _check_py_test_file(old_src: str, new_src: str, path: str, *, planned: bool = False) -> str | None:
    if not old_src:
        try:
            new_tree = ast.parse(new_src)
            new_src = ast.unparse(_ComputedValues(new_tree).visit(new_tree))
        except SyntaxError:
            pass                                  # check_py_test_file names it
    if planned and old_src:
        return check_planned_py_test_file(old_src, new_src, path)
    return check_py_test_file(old_src, new_src, path)


def _git_show_bytes(tree: str | Path, rev_path: str) -> tuple[int, bytes]:
    proc = subprocess.run(
        ["git", "show", rev_path], cwd=str(tree), capture_output=True, check=False, timeout=60,
    )
    return proc.returncode, proc.stdout


def _decode_test_bytes(raw: bytes, path: str) -> tuple[str | None, str | None]:
    is_code = Path(path).suffix.lower() in _CODE_EXTS or _is_pyproject_toml(path) or _is_package_json(path)
    if b"\x00" in raw:
        return (None, f"refused: unreadable binary test source: {path}") if is_code else (None, None)
    try:
        return raw.decode("utf-8"), None
    except UnicodeDecodeError:
        return (None, f"refused: unreadable binary test source: {path}") if is_code else (None, None)


def _read_git_text(tree: str | Path, rev: str, path: str, label: str) -> tuple[str | None, str | None]:
    rc, raw = _git_show_bytes(tree, f"{rev}:{path}")
    if rc != 0:
        return None, f"refused: could not read {label} {path} at {rev[:12]}"
    return _decode_test_bytes(raw, path)


def _read_config_pair(
    tree: str | Path, base_sha: str, head_sha: str, status: str, path: str,
) -> tuple[str | None, str | None, str | None]:
    old_src, old_err = ("", None) if status.startswith("A") else _read_git_text(tree, base_sha, path, "base config")
    if old_src is None:
        return None, None, old_err
    new_src, new_err = ("", None) if status.startswith("D") else _read_git_text(tree, head_sha, path, "modified config")
    if new_src is None:
        return None, None, new_err
    return old_src, new_src, None


def _check_one_test_file(
    tree: str | Path, base_sha: str, head_sha: str, status: str, path: str,
    *, declared_paths: set[str] | None = None,
) -> str | None:
    if _is_pyproject_toml(path) or _is_package_json(path):
        old_src, new_src, cfg_err = _read_config_pair(tree, base_sha, head_sha, status, path)
        if cfg_err is not None or old_src is None or new_src is None:
            return cfg_err
        return (
            _check_pyproject_toml(old_src, new_src, path)
            if _is_pyproject_toml(path)
            else _check_package_json(old_src, new_src, path)
        )
    if status.startswith("D"):
        return f"refused: deletes existing test file {path}"
    if _is_test_config_file(path):
        return f"refused: test config / conftest modified: {path}"
    new_src, new_err = _read_git_text(tree, head_sha, path, "modified test file")
    if new_src is None:
        return new_err
    old_src = ""
    if not status.startswith("A"):
        old_dec, old_err = _read_git_text(tree, base_sha, path, "base test file")
        if old_dec is None:
            return old_err
        old_src = old_dec
    planned = _path_declared(path, declared_paths)
    if not _is_python_file(path):
        return _check_non_py_test_file(old_src, new_src, path, planned=planned)
    return _check_py_test_file(old_src, new_src, path, planned=planned)


def _check_test_diff(
    tree: str | Path, base_sha: str, head_sha: str, slug: str,
    *, declared_paths: set[str] | None = None, asked: set[str] | frozenset[str] = frozenset(),
) -> str | None:
    """`asked`: files that start_merge.py asked the owner about, left out to learn if anything else stops the merge."""
    for ref in (base_sha, head_sha):    # an empty or option-shaped ref would diff nothing, or inject a flag
        if not isinstance(ref, str) or not ref.strip() or ref.startswith("-"):
            return f"test-diff guard got an empty or malformed ref {ref!r}"
        rc, _, _ = git(["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"], str(tree))
        if rc != 0:
            return f"test-diff guard could not resolve ref {ref!r} to a commit"
    rc, out, err = git(["diff", "--name-status", "--no-renames", "-z", f"{base_sha}..{head_sha}"], str(tree), strip=False)
    if rc != 0:
        return f"could not read git diff for test-diff guard: {err[:300]}"
    tokens = [t for t in out.split("\0") if t]
    own_prefix = f"_plans/{slug}/"
    errors: list[str] = []
    for i in range(0, len(tokens) - 1, 2):
        status, path = tokens[i], tokens[i + 1]
        if path.startswith(own_prefix) or path in asked:
            continue
        if not (_is_test_or_config_file(path) or _is_pyproject_toml(path) or _is_package_json(path)):
            continue
        if err_msg := _check_one_test_file(tree, base_sha, head_sha, status, path, declared_paths=declared_paths):
            errors.append(err_msg)
    return "\n".join(errors) or None
