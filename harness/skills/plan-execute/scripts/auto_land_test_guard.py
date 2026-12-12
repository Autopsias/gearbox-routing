"""Fail-closed, strictly provably-additive test-diff guard for auto-land."""

from __future__ import annotations

from pathlib import Path
import re
import subprocess

from auto_land_py_ast import check_py_test_file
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
    if any(part.lower() in _TEST_DIR_NAMES for part in p.parts[:-1]):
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


def _check_non_py_test_file(old_src: str, new_src: str, path: str) -> str | None:
    if old_src and old_src != new_src:
        return f"refused: existing non-Python test file modified: {path}"
    if old_src:
        return None
    bad_added = [ln.strip()[:80] for ln in new_src.splitlines() if _NON_PY_FORBIDDEN_RE.search(ln)]
    if bad_added:
        return f"refused: diff adds disallowed/skip/disable construct in {path}: {bad_added[:3]}"
    return None


def _check_py_test_file(old_src: str, new_src: str, path: str) -> str | None:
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


def _check_one_test_file(tree: str | Path, base_sha: str, head_sha: str, status: str, path: str) -> str | None:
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
    if not _is_python_file(path):
        return _check_non_py_test_file(old_src, new_src, path)
    return _check_py_test_file(old_src, new_src, path)


def _check_test_diff(tree: str | Path, base_sha: str, head_sha: str, slug: str) -> str | None:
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
    for i in range(0, len(tokens) - 1, 2):
        status, path = tokens[i], tokens[i + 1]
        if path.startswith(own_prefix):
            continue
        if not (_is_test_or_config_file(path) or _is_pyproject_toml(path) or _is_package_json(path)):
            continue
        if err_msg := _check_one_test_file(tree, base_sha, head_sha, status, path):
            return err_msg
    return None
