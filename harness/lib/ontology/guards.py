"""Runtime guard matching, stdlib frontmatter/JSON validation, and repo scanner."""
from __future__ import annotations

import ast
import functools
import hashlib
import json
import os
import re
import stat
import subprocess
import threading
from pathlib import Path
from typing import Any

from lib.ontology.anchor import find_enum_line
from lib.ontology.ddl_extract import (
    _CHECK_IN_RE,
    _QUOTED_STR_RE as _SQL_QUOTED_STR_RE,
    _clean_ident,
    _extract_balanced_parens,
    _strip_sql_comments,
)
from lib.ontology.frontmatter import parse_frontmatter  # noqa: F401

_QUOTED_STR_RE = re.compile(r"'([^'\\]*(?:\\.[^'\\]*)*)'|\"([^\"\\]*(?:\\.[^\"\\]*)*)\"")
_SQL_TABLE_STMT_RE = re.compile(r"\b(?:CREATE\s+(?:TEMP(?:ORARY)?\s+)?TABLE|ALTER\s+TABLE)\b", re.IGNORECASE)
_WORD_BYTES = frozenset(b"abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_")
_FORK_MIN_FILES = 256
_CACHE_VERSION = 1
_BwSpec = tuple[int, str, bytes, list[str], list[bytes], re.Pattern[str], bool, tuple[re.Pattern[str], ...]]
_EnumCheck = tuple[str, list[bytes], set[str], int]
_BwHit = tuple[int, str, int, int]


def _f(code: str, path: str, message: str, **extra: Any) -> dict[str, Any]:
    return {"code": code, "path": path, "message": message, **extra}


def normalize_relpath(relpath: str) -> str:
    """Normalize a repo-relative path to POSIX separators without leading './'."""
    return relpath.replace("\\", "/").removeprefix("./") if not relpath.replace("\\", "/").startswith("././") else re.sub(r"^(?:\./)+", "", relpath.replace("\\", "/"))


@functools.lru_cache(maxsize=256)
def _compile_glob(pattern: str) -> re.Pattern[str]:
    pat = normalize_relpath(pattern)
    regex = re.sub(r"\*\*/|\*\*|\*|\?|.", lambda m: {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*", "?": "[^/]"}.get(m.group(0), re.escape(m.group(0))), pat)
    return re.compile(f"^{regex}$")


def glob_match(pattern: str, relpath: str) -> bool:
    """Match a repo-relative glob where '**/' matches zero or more directories."""
    return _compile_glob(pattern).match(normalize_relpath(relpath)) is not None


def match_runtime_guards(contract: dict[str, Any], relpath: str) -> list[dict[str, Any]]:
    """Return every non-rejected runtime_guard matching relpath in contract order."""
    target = normalize_relpath(relpath)
    return [
        g for g in (contract.get("runtime_guards") or [])
        if isinstance(g, dict) and g.get("status") != "rejected" and isinstance(g.get("path_glob"), str) and g["path_glob"] and glob_match(g["path_glob"], target)
    ]


def validate_guarded_text(contract: dict[str, Any], guard: dict[str, Any], text: str) -> list[dict[str, Any]]:
    """Validate file text against a single runtime_guard record."""
    from lib.ontology.engine import validate_record

    fmt, entity = guard.get("format"), guard.get("entity")
    if not isinstance(entity, str) or not entity:
        return [_f("invalid_guard", "$", "Guard missing entity name")]
    if fmt == "frontmatter":
        record, errs = parse_frontmatter(text)
        if errs or record is None:
            return errs
    elif fmt == "json":
        try:
            record = json.loads(text)
        except json.JSONDecodeError as exc:
            return [_f("invalid_json", "$", f"Invalid JSON: {exc.msg}")]
        if not isinstance(record, dict):
            return [_f("invalid_json", "$", "Guarded JSON root must be an object")]
    else:
        return [_f("invalid_guard", "$", f"Unsupported guard format '{fmt}'")]
    try:
        return validate_record(contract, entity, record)
    except ValueError as exc:
        return [_f("invalid_entity", "$", str(exc))]


def _parse_canonical_source(source: str) -> tuple[str, int | None]:
    p, sep, ln = source.rpartition(":")
    return (normalize_relpath(p), int(ln)) if sep and ln.isdigit() else (normalize_relpath(source), None)


def _extract_container_text(lines: list[str], start_line: int) -> tuple[str, int]:
    idx0 = max(0, start_line - 1)
    if idx0 < len(lines) and lines[idx0].lstrip().startswith("class "):
        base_indent, body, end_line = len(lines[idx0]) - len(lines[idx0].lstrip()), [], start_line
        for offset, line in enumerate(lines[idx0 + 1 : idx0 + 60], 1):
            if line.strip() and (len(line) - len(line.lstrip())) <= base_indent:
                break
            body.append(line)
            end_line = start_line + offset
        return "\n".join(body), end_line
    buf, depth, started, end_line = [], 0, False, start_line
    for offset, line in enumerate(lines[idx0 : idx0 + 41]):
        buf.append(line)
        end_line = start_line + offset
        depth += sum(line.count(c) for c in "[({") - sum(line.count(c) for c in "])}")
        started = started or any(c in line for c in "[({")
        if started and depth <= 0:
            break
    return "\n".join(buf), end_line


def _quoted_strings(text: str) -> list[str]:
    return [m.group(1) if m.group(1) is not None else m.group(2) for m in _QUOTED_STR_RE.finditer(text)]


def _extract_py_enum_values(text: str, start_line: int) -> list[str] | None:
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return None
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and (node.lineno == start_line or any(d.lineno == start_line for d in node.decorator_list)):
            vals = [s.value.value for s in node.body if isinstance(s, (ast.Assign, ast.AnnAssign)) and isinstance(s.value, ast.Constant) and isinstance(s.value.value, str) and s.value.value]
            return list(dict.fromkeys(vals))
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.lineno == start_line and node.value is not None:
            val_node = node.value.args[0] if isinstance(node.value, ast.Call) and len(node.value.args) == 1 else node.value
            if isinstance(val_node, (ast.List, ast.Tuple, ast.Set)):
                vals = [e.value for e in val_node.elts if isinstance(e, ast.Constant) and isinstance(e.value, str) and e.value]
                if vals and len(vals) == len(val_node.elts):
                    return list(dict.fromkeys(vals))
    return None


def _extract_sql_check_values(lines: list[str], start_line: int, ename: str, expected: list[str]) -> list[str] | None:
    cleaned = _strip_sql_comments("\n".join(lines[max(0, start_line - 1) :]))
    match = _SQL_TABLE_STMT_RE.search(cleaned)
    if match is None or cleaned[: match.start()].count("\n") > 0:
        return None
    if match.group(0).upper().startswith("CREATE"):
        open_idx = cleaned.find("(", match.end())
        parsed = _extract_balanced_parens(cleaned, open_idx) if open_idx != -1 else None
        if parsed is None:
            return None
        stmt_body = parsed[0]
    else:
        semi, nl = cleaned.find(";", match.end()), cleaned.find("\n", match.end())
        stmt_body = cleaned[match.end() : (semi if semi != -1 else (nl if nl != -1 else len(cleaned)))]
    clauses: list[tuple[str, list[str]]] = []
    for cm in _CHECK_IN_RE.finditer(stmt_body):
        col = _clean_ident(cm.group(1))
        vals = list(dict.fromkeys(v.replace("''", "'") for v in _SQL_QUOTED_STR_RE.findall(cm.group(2)) if v))
        if col and vals:
            clauses.append((col, vals))
    if not clauses:
        return None
    if len(clauses) == 1:
        return clauses[0][1]
    base_ename = re.sub(r"_\d+$", "", ename)
    col_matches = [(len(col), vals) for col, vals in clauses if base_ename == col or base_ename.endswith(f"_{col}")]
    if col_matches:
        return max(col_matches, key=lambda x: x[0])[1]
    exp_set = set(expected)
    return max(clauses, key=lambda c: len(set(c[1]) & exp_set))[1]


def _extract_source_literals(text: str, c_path: str, c_line: int, ename: str, expected: list[str]) -> list[str]:
    lines = text.splitlines()
    idx0 = max(0, c_line - 1)
    if c_path.endswith(".py") and idx0 < len(lines):
        if (py_vals := _extract_py_enum_values(text, c_line)) is not None:
            return py_vals
    if (sql_vals := _extract_sql_check_values(lines, c_line, ename, expected)) is not None:
        return sql_vals
    return _quoted_strings(_extract_container_text(lines, c_line)[0])


def _anchored_literals(text: str, c_path: str, c_line: int, ename: str, expected: list[str]) -> list[str]:
    found = _extract_source_literals(text, c_path, c_line, ename, expected)
    if set(found) != set(expected) and (ln := find_enum_line(text, c_path, ename)) not in (None, c_line):
        found = _extract_source_literals(text, c_path, ln, ename, expected)
    return found


def _line_matches_enum(lines: list[str], idx: int, val_set: set[str], threshold: int) -> tuple[bool, int]:
    line = lines[idx - 1]
    if line.lstrip().startswith(("#", "//", "/*", "*")) or not any(c in line for c in "[({"):
        return False, idx
    buf_text, end_line = _extract_container_text(lines, idx)
    return (sum(1 for v in val_set if v in buf_text) >= threshold and len(set(_quoted_strings(buf_text)) & val_set) >= threshold), end_line


def _read_fd_bytes(rel: str, dir_fd: int) -> bytes:
    with os.fdopen(os.open(rel, os.O_RDONLY, dir_fd=dir_fd), "rb") as fh:
        return fh.read()


def _enum_anchors(values: list[str], threshold: int) -> list[bytes]:
    return [v.encode("utf-8") for v in sorted(values, key=len, reverse=True)[: len(values) - threshold + 1]] if values and 0 < threshold <= len(values) else []


def _match_globs_cached(tracked: list[str], globs: tuple[str, ...], cache: dict[tuple[str, ...], list[str]]) -> list[str]:
    if globs not in cache:
        cache[globs] = tracked if not globs else [r for r in tracked if any(glob_match(g, r) for g in globs)]
    return cache[globs]


def _scan_enum_file(ename: str, rel: str, text: str, val_set: set[str], threshold: int, out: list[dict[str, Any]]) -> None:
    if sum(1 for v in val_set if v in text) < threshold:
        return
    lines = text.splitlines()
    for idx in range(1, len(lines) + 1):
        matched, end_line = _line_matches_enum(lines, idx, val_set, threshold)
        if matched and not (end_line > idx and any(_line_matches_enum(lines, i, val_set, threshold)[0] for i in range(idx + 1, end_line + 1))):
            out.append(_f("duplicate_enum_literal", rel, f"Duplicate literal list for enum '{ename}'", enum=ename, line=idx))


def _is_excluded_line(line_text: str, start: int, end: int, exclude_res: tuple[re.Pattern[str], ...]) -> bool:
    return any(m.start() <= start and end <= m.end() for pat in exclude_res for m in pat.finditer(line_text))


def _scan_bw_line(
    line: str, term_re: re.Pattern[str], allowed: list[str], exclude_res: tuple[re.Pattern[str], ...], line_no: int, rule_idx: int, rel: str, hits: list[_BwHit]
) -> None:
    spans = [m.span() for form in allowed if form in line for m in re.finditer(re.escape(form), line)]
    for match in term_re.finditer(line):
        if not any(a0 <= match.start() and match.end() <= a1 for a0, a1 in spans) and not _is_excluded_line(line, match.start(), match.end(), exclude_res):
            hits.append((rule_idx, rel, line_no, len(line[: match.start()].encode("utf-8")) + 1))


def _is_allowed_bytes(line_b: bytes, rel_off: int, tlen: int, allowed_b: list[bytes]) -> bool:
    for ab in allowed_b:
        p = line_b.find(ab)
        while p != -1:
            if p <= rel_off and rel_off + tlen <= p + len(ab):
                return True
            p = line_b.find(ab, p + 1)
    return False


def _check_bw_line_decoded(
    line_b: bytes, rel_off: int, tlen: int, term_re: re.Pattern[str], allowed: list[str], exclude_res: tuple[re.Pattern[str], ...], check_word: bool
) -> bool:
    line_text = line_b.decode("utf-8", "replace")
    char_start = len(line_b[:rel_off].decode("utf-8", "replace"))
    if check_word and (
        not any(m.start() == char_start for m in term_re.finditer(line_text))
        or any(m.start() <= char_start and char_start + tlen <= m.end() for f in allowed if f in line_text for m in re.finditer(re.escape(f), line_text))
    ):
        return False
    return not _is_excluded_line(line_text, char_start, char_start + tlen, exclude_res)


def _scan_bw_bytes_fast(rel: str, data: bytes, spec: _BwSpec, hits: list[_BwHit]) -> None:
    rule_idx, _, term_b, allowed, allowed_b, term_re, _, exclude_res = spec
    pos, n, tlen, line_no, prev_nl = data.find(term_b), len(data), len(term_b), 1, 0
    while pos != -1:
        before, after = (data[pos - 1] if pos > 0 else 0), (data[pos + tlen] if pos + tlen < n else 0)
        non_ascii = before >= 0x80 or after >= 0x80
        if non_ascii or (before not in _WORD_BYTES and after not in _WORD_BYTES):
            line_no += data.count(b"\n", prev_nl, pos)
            line_start, prev_nl, line_end = data.rfind(b"\n", 0, pos) + 1, pos, data.find(b"\n", pos)
            line_b, rel_off = data[line_start : (n if line_end == -1 else line_end)], pos - line_start
            hit = _check_bw_line_decoded(line_b, rel_off, tlen, term_re, allowed, exclude_res, True) if non_ascii else (not _is_allowed_bytes(line_b, rel_off, tlen, allowed_b) and (not exclude_res or _check_bw_line_decoded(line_b, rel_off, tlen, term_re, allowed, exclude_res, False)))
            if hit:
                hits.append((rule_idx, rel, line_no, rel_off + 1))
        pos = data.find(term_b, pos + tlen)


def _scan_bw_file(rel: str, data: bytes, rule_indices: list[int], bw_specs: list[_BwSpec], hits: list[_BwHit]) -> None:
    has_cr, decoded_lines = b"\r" in data, None
    for rule_idx in rule_indices:
        spec = bw_specs[rule_idx]
        _, term, term_b, allowed, _, term_re, is_ascii_word, exclude_res = spec
        if is_ascii_word and not has_cr:
            _scan_bw_bytes_fast(rel, data, spec, hits)
        elif term_b in data:
            decoded_lines = data.decode("utf-8", "replace").splitlines() if decoded_lines is None else decoded_lines
            for line_no, line in enumerate(decoded_lines, 1):
                if term in line:
                    _scan_bw_line(line, term_re, allowed, exclude_res, line_no, rule_idx, rel, hits)


def _scan_chunk(
    root_str: str, enum_work: list[tuple[str, list[_EnumCheck]]], bw_work: list[tuple[str, list[int]]], bw_specs: list[_BwSpec]
) -> tuple[list[tuple[str, str, int]], list[_BwHit]]:
    enum_hits: list[tuple[str, str, int]] = []
    hits: list[_BwHit] = []
    dir_fd = os.open(root_str, os.O_RDONLY)
    try:
        for rel, checks in enum_work:
            try:
                data = _read_fd_bytes(rel, dir_fd)
            except OSError:
                continue
            text = None
            for ename, anchors, val_set, threshold in checks:
                if not anchors or any(a in data for a in anchors):
                    text = data.decode("utf-8", "replace") if text is None else text
                    found_local: list[dict[str, Any]] = []
                    _scan_enum_file(ename, rel, text, val_set, threshold, found_local)
                    enum_hits.extend((ename, rel, int(f["line"])) for f in found_local)
        for rel, rule_indices in bw_work:
            try:
                data = _read_fd_bytes(rel, dir_fd)
            except OSError:
                continue
            _scan_bw_file(rel, data, rule_indices, bw_specs, hits)
    finally:
        os.close(dir_fd)
    return enum_hits, hits


def _run_parallel_scan(
    root_str: str, enum_work: list[tuple[str, list[_EnumCheck]]], bw_work: list[tuple[str, list[int]]], bw_specs: list[_BwSpec]
) -> tuple[list[tuple[str, str, int]], list[_BwHit]]:
    if not (hasattr(os, "fork") and (len(enum_work) + len(bw_work)) >= _FORK_MIN_FILES and threading.active_count() == 1):
        return _scan_chunk(root_str, enum_work, bw_work, bw_specs)
    nw, pipes, pids = min(8, os.cpu_count() or 4), [], []
    for i in range(nw):
        r_fd, w_fd = os.pipe()
        pid = os.fork()
        if pid == 0:
            os.close(r_fd)
            for prev_r in pipes:
                os.close(prev_r)
            try:
                msg_b = json.dumps({"ok": _scan_chunk(root_str, enum_work[i::nw], bw_work[i::nw], bw_specs)}).encode("utf-8")
            except (OSError, ValueError, RuntimeError) as exc:
                msg_b = json.dumps({"err": str(exc)}).encode("utf-8")
            with os.fdopen(w_fd, "wb") as wf:
                wf.write(msg_b)
            os._exit(0)
        os.close(w_fd)
        pipes.append(r_fd)
        pids.append(pid)
    enum_hits: list[tuple[str, str, int]] = []
    bw_hits: list[_BwHit] = []
    try:
        for r_fd in pipes:
            with os.fdopen(r_fd, "rb") as rf:
                msg = json.loads(rf.read().decode("utf-8"))
            if "err" in msg:
                raise RuntimeError(msg["err"])
            enum_hits.extend((str(e[0]), str(e[1]), int(e[2])) for e in msg["ok"][0])
            bw_hits.extend((int(h[0]), str(h[1]), int(h[2]), int(h[3])) for h in msg["ok"][1])
    finally:
        for pid in pids:
            os.waitpid(pid, 0)
    return enum_hits, bw_hits


def _build_scan_work(
    contract: dict[str, Any], tracked: list[str]
) -> tuple[list[tuple[str, dict[str, Any], str | None, list[str]]], dict[str, list[_EnumCheck]], list[_BwSpec], dict[str, list[int]]]:
    glob_cache: dict[tuple[str, ...], list[str]] = {}
    enum_meta: list[tuple[str, dict[str, Any], str | None, list[str]]] = []
    enum_by_file: dict[str, list[_EnumCheck]] = {}
    for ename, espec in (contract.get("enums") or {}).items():
        if not isinstance(espec, dict) or espec.get("status") == "rejected":
            continue
        values = [str(v) for v in espec.get("values") or []]
        c_path = _parse_canonical_source(espec["canonical_source"])[0] if isinstance(espec.get("canonical_source"), str) and espec["canonical_source"] else None
        enum_meta.append((ename, espec, c_path, values))
        globs = tuple(str(g) for g in espec.get("forbid_literal_duplication_in") or [])
        if globs:
            val_set = set(values)
            threshold = len(val_set) if len(val_set) <= 10 else max(3, int(len(val_set) * 0.8))
            check = (ename, _enum_anchors(values, threshold), val_set, threshold)
            for rel in _match_globs_cached(tracked, globs, glob_cache):
                if rel != c_path:
                    enum_by_file.setdefault(rel, []).append(check)
    bw_specs: list[_BwSpec] = []
    bw_by_file: dict[str, list[int]] = {}
    for item in contract.get("forbidden_bare_words") or []:
        if not isinstance(item, dict) or item.get("status") == "rejected":
            continue
        idx, term = len(bw_specs), item["term"]
        term_b, allowed = term.encode("utf-8"), [str(x) for x in item.get("allowed_qualified_forms") or []]
        exclude_res = tuple(re.compile(str(p)) for p in (item.get("exclude_patterns") or []) if isinstance(p, str) and p)
        c_path = _parse_canonical_source(item["canonical_source"])[0] if isinstance(item.get("canonical_source"), str) and item["canonical_source"] else None
        bw_specs.append((idx, term, term_b, allowed, [f.encode("utf-8") for f in allowed], re.compile(rf"\b{re.escape(term)}\b"), term.isascii() and all(b in _WORD_BYTES for b in term_b), exclude_res))
        for rel in _match_globs_cached(tracked, tuple(str(g) for g in item.get("scan_globs") or []), glob_cache):
            if rel != c_path:
                bw_by_file.setdefault(rel, []).append(idx)
    return enum_meta, enum_by_file, bw_specs, bw_by_file


def _scan_cache_io(root: Path, contract: dict[str, Any], save_files: dict[str, list[Any]] | None = None) -> dict[str, list[Any]]:
    csha = hashlib.sha256(json.dumps({"enums": contract.get("enums"), "forbidden_bare_words": contract.get("forbidden_bare_words")}, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    cdir = Path(os.environ.get("ONTOLOGY_SCAN_CACHE_DIR") or (Path.home() / ".cache" / "ontology-scan"))
    cpath = cdir / f"{hashlib.sha256(f'{root.resolve()}\0{csha}'.encode('utf-8')).hexdigest()[:24]}.json"
    if save_files is not None:
        try:
            cdir.mkdir(parents=True, exist_ok=True)
            tmp = cpath.with_name(f".{cpath.name}.{os.getpid()}.tmp")
            tmp.write_text(json.dumps({"v": _CACHE_VERSION, "contract_sha256": csha, "files": save_files}, separators=(",", ":")), encoding="utf-8")
            os.replace(tmp, cpath)
        except OSError:
            pass
        return save_files
    try:
        raw = json.loads(cpath.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and raw.get("v") == _CACHE_VERSION and raw.get("contract_sha256") == csha and isinstance(raw.get("files"), dict):
            return raw["files"]
    except (OSError, ValueError):
        pass
    return {}


def _merge_scan_misses(
    enum_hits: list[tuple[str, str, int]], bw_hits: list[_BwHit], new_enum: list[tuple[str, str, int]], new_bw: list[_BwHit], miss_stats: dict[str, tuple[int, int]], next_cache: dict[str, list[Any]]
) -> None:
    enum_hits.extend(new_enum)
    bw_hits.extend(new_bw)
    e_map: dict[str, list[list[Any]]] = {}
    b_map: dict[str, list[list[int]]] = {}
    for ename, rel, ln in new_enum:
        e_map.setdefault(rel, []).append([ename, ln])
    for ridx, rel, ln, col in new_bw:
        b_map.setdefault(rel, []).append([ridx, ln, col])
    next_cache.update({rel: [mt, sz, e_map.get(rel, []), b_map.get(rel, [])] for rel, (mt, sz) in miss_stats.items()})


def _scan_with_cache(
    root: Path, contract: dict[str, Any], enum_by_file: dict[str, list[_EnumCheck]], bw_by_file: dict[str, list[int]], bw_specs: list[_BwSpec]
) -> tuple[list[tuple[str, str, int]], list[_BwHit]]:
    cached = _scan_cache_io(root, contract)
    enum_hits: list[tuple[str, str, int]] = []
    bw_hits: list[_BwHit] = []
    miss_enum: list[tuple[str, list[_EnumCheck]]] = []
    miss_bw: list[tuple[str, list[int]]] = []
    miss_stats: dict[str, tuple[int, int]] = {}
    next_cache: dict[str, list[Any]] = {}
    dir_fd = os.open(str(root), os.O_RDONLY)
    try:
        for rel in set(enum_by_file) | set(bw_by_file):
            try:
                st = os.stat(rel, dir_fd=dir_fd)
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            entry = cached.get(rel)
            if isinstance(entry, list) and len(entry) == 4 and entry[0] == st.st_mtime_ns and entry[1] == st.st_size:
                enum_hits.extend((str(e[0]), rel, int(e[1])) for e in entry[2])
                bw_hits.extend((int(h[0]), rel, int(h[1]), int(h[2])) for h in entry[3])
                next_cache[rel] = entry
                continue
            miss_stats[rel] = (st.st_mtime_ns, st.st_size)
            if rel in enum_by_file:
                miss_enum.append((rel, enum_by_file[rel]))
            if rel in bw_by_file:
                miss_bw.append((rel, bw_by_file[rel]))
    finally:
        os.close(dir_fd)
    if miss_stats:
        _merge_scan_misses(enum_hits, bw_hits, *_run_parallel_scan(str(root), miss_enum, miss_bw, bw_specs), miss_stats, next_cache)
    if miss_stats or len(next_cache) != len(cached):
        _scan_cache_io(root, contract, save_files=next_cache)
    return enum_hits, bw_hits


def scan_repo(contract: dict[str, Any], repo_root: str | Path) -> list[dict[str, Any]]:
    """Scan git-tracked files for duplicate enum literals, canonical drift, and bare words."""
    root = Path(repo_root)
    proc = subprocess.run(["git", "--no-optional-locks", "-C", str(root), "ls-files", "-z"], capture_output=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"git ls-files failed ({proc.returncode}): {proc.stderr.decode('utf-8', 'replace').strip()}")
    tracked = [p.decode("utf-8", "surrogateescape") for p in proc.stdout.split(b"\x00") if p]
    tracked_set, tracked_order, out = set(tracked), {r: i for i, r in enumerate(tracked)}, []
    enum_meta, enum_by_file, bw_specs, bw_by_file = _build_scan_work(contract, tracked)
    enum_hits, bw_hits = _scan_with_cache(root, contract, enum_by_file, bw_by_file, bw_specs)
    hits_by_enum: dict[str, list[tuple[str, int]]] = {}
    for ename, rel, ln in enum_hits:
        hits_by_enum.setdefault(ename, []).append((rel, ln))
    for ename, espec, c_path, values in enum_meta:
        if c_path is not None:
            _, c_line = _parse_canonical_source(espec["canonical_source"])
            if c_path not in tracked_set:
                out.append(_f("invalid_canonical_source", c_path, f"Enum '{ename}' canonical_source is not tracked by git", enum=ename, line=c_line or 1))
            else:
                src_file = root / c_path
                try:
                    src_text = src_file.read_text(encoding="utf-8", errors="replace") if src_file.is_file() else None
                except OSError:
                    src_text = None
                if src_text is None:
                    out.append(_f("missing_canonical_source", c_path, f"Enum '{ename}' canonical_source is missing or not a regular file", enum=ename, line=c_line or 1))
                elif set(found := _anchored_literals(src_text, c_path, c_line or 1, ename, values)) != set(values):
                    out.append(_f("canonical_drift", c_path, f"Enum '{ename}' drifted from canonical_source", enum=ename, line=c_line or 1, expected=values, actual=found))
        out.extend(_f("duplicate_enum_literal", rel, f"Duplicate literal list for enum '{ename}'", enum=ename, line=ln) for rel, ln in sorted(hits_by_enum.get(ename, ()), key=lambda x: (tracked_order[x[0]], x[1])))
    bw_hits.sort(key=lambda h: (h[0], tracked_order[h[1]], h[2], h[3]))
    out.extend(_f("forbidden_bare_word", rel, f"Forbidden bare word '{bw_specs[r][1]}'; use: {', '.join(bw_specs[r][3])}", line=ln, column=col, term=bw_specs[r][1], allowed_qualified_forms=bw_specs[r][3]) for r, rel, ln, col in bw_hits)
    return out
