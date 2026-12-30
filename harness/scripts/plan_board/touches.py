"""Touches normalizer and conservative pairwise overlap checker (stdlib only)."""

from __future__ import annotations

from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum
import os
from pathlib import Path
import posixpath
import re
from typing import Any

_PLACEHOLDERS: frozenset[str] = frozenset({"", "[]", "none", "null", "n/a"})
_MULTI_SLASH_RE = re.compile(r"/+")
_GLOB_CHARS = frozenset("*?[")
_NFA_PAIR_LIMIT = 4000

__all__ = [
    "NormalizedTouch",
    "TouchKind",
    "find_overlapping_touches",
    "normalize_touch_token",
    "parse_touches",
    "touches_overlap",
]


class TouchKind(str, Enum):
    """Classification of a normalized repo-relative touch expression."""

    EXACT = "exact"
    DIR_PREFIX = "dir_prefix"
    GLOB = "glob"


@dataclass(frozen=True)
class NormalizedTouch:
    """One normalized, repo-scoped touch expression."""

    repo_id: str
    pattern: str
    kind: TouchKind


def _strip_backticks(token: str) -> str:
    cur = token.strip()
    if len(cur) >= 2 and cur[0] == "`" and cur[-1] == "`":
        return cur[1:-1].strip()
    return cur


def _find_trailing_annotation_open(text: str) -> int | None:
    if not text or text[-1] not in (")", "]"):
        return None
    close_ch = text[-1]
    open_ch = "(" if close_ch == ")" else "["
    depth = 0
    for idx in range(len(text) - 1, -1, -1):
        ch = text[idx]
        if ch == close_ch:
            depth += 1
        elif ch == open_ch:
            depth -= 1
            if depth == 0:
                return idx if idx > 0 and text[idx - 1].isspace() else None
    return None


def _strip_trailing_annotations(token: str) -> str:
    cur = token.strip()
    while True:
        open_idx = _find_trailing_annotation_open(cur)
        if open_idx is None:
            return cur
        cur = cur[:open_idx].rstrip()


_FS_CASE_CACHE: dict[int, bool] = {}


def _is_case_insensitive_fs(repo_root: str) -> bool:
    if not repo_root:
        return False
    try:
        real = os.path.realpath(os.path.expanduser(repo_root))
        st = os.stat(real)
    except OSError:
        return False
    if st.st_dev in _FS_CASE_CACHE:
        return _FS_CASE_CACHE[st.st_dev]
    result = False
    cur = Path(real)
    while cur != cur.parent:
        name = cur.name
        if any(ch.isalpha() for ch in name):
            swapped = cur.parent / name.swapcase()
            try:
                result = os.path.samefile(cur, swapped)
            except OSError:
                result = False
            break
        cur = cur.parent
    _FS_CASE_CACHE[st.st_dev] = result
    return result


def _relativize_to_repo_root(path: str, repo_root: str, *, case_insensitive: bool = False) -> str:
    if not repo_root or not (path.startswith("/") or path.startswith("~/")):
        return path
    had_slash = path.endswith("/")
    norm_root = posixpath.normpath(os.path.expanduser(repo_root.replace("\\", "/")))
    if not norm_root.startswith("/"):
        return path
    norm_path = posixpath.normpath(os.path.expanduser(path))
    cmp_path = norm_path.lower() if case_insensitive else norm_path
    cmp_root = norm_root.lower() if case_insensitive else norm_root
    if cmp_path == cmp_root:
        return "*"
    prefix = "/" if cmp_root == "/" else f"{cmp_root}/"
    if cmp_path.startswith(prefix):
        rel = norm_path[len(prefix) :]
        return f"{rel}/" if had_slash else rel
    return path


def _normalize_path_text(raw: str) -> str:
    path = raw.replace("\\", "/")
    had_dot_prefix = False
    while path.startswith("./"):
        had_dot_prefix = True
        path = path[2:]
    path = _MULTI_SLASH_RE.sub("/", path)
    if not path:
        return "**" if had_dot_prefix else ""
    if path == ".":
        return "**"
    had_slash = path.endswith("/")
    is_abs = path.startswith("/")
    stack: list[str] = []
    had_segment = False
    for p in path.split("/"):
        if not p or p == ".":
            continue
        had_segment = True
        if p == "..":
            if stack and stack[-1] != ".." and not any(ch in _GLOB_CHARS for ch in stack[-1]):
                stack.pop()
            elif not is_abs:
                stack.append(p)
        else:
            stack.append(p)
    if not stack:
        return "/" if is_abs else ("**" if had_segment else "")
    joined = ("/" if is_abs else "") + "/".join(stack)
    return f"{joined}/" if had_slash else joined


def normalize_touch_token(raw: str, repo_root: str = "") -> tuple[str, TouchKind] | None:
    """Normalize one raw touch token into ``(pattern, TouchKind)`` or ``None``."""
    token = _strip_backticks(raw)
    if token.lower() in _PLACEHOLDERS:
        return None
    token = _strip_backticks(_strip_trailing_annotations(token))
    if token.lower() in _PLACEHOLDERS:
        return None
    ci = _is_case_insensitive_fs(repo_root)
    token = _relativize_to_repo_root(token.replace("\\", "/"), repo_root, case_insensitive=ci)
    normalized = _normalize_path_text(token)
    if not normalized or normalized.lower() in _PLACEHOLDERS:
        return None
    if ci:
        normalized = normalized.lower()
    if any(ch in _GLOB_CHARS for ch in normalized):
        return normalized, TouchKind.GLOB
    if normalized.endswith("/"):
        return normalized, TouchKind.DIR_PREFIX
    return normalized, TouchKind.EXACT


def _protected_span_mask(line: str) -> list[bool]:
    paren_stack: list[int] = []
    bracket_stack: list[int] = []
    delta = [0] * (len(line) + 1)
    for idx, ch in enumerate(line):
        if ch == "(":
            paren_stack.append(idx)
        elif ch == ")" and paren_stack:
            delta[paren_stack.pop()] += 1
            delta[idx + 1] -= 1
        elif ch == "[":
            bracket_stack.append(idx)
        elif ch == "]" and bracket_stack:
            delta[bracket_stack.pop()] += 1
            delta[idx + 1] -= 1
    mask: list[bool] = []
    depth = 0
    for idx in range(len(line)):
        depth += delta[idx]
        mask.append(depth > 0)
    return mask


def _split_touch_string(text: str) -> list[str]:
    parts: list[str] = []
    for line in text.splitlines():
        protected = _protected_span_mask(line)
        start = 0
        for idx, ch in enumerate(line):
            if ch in ",;" and not protected[idx]:
                token = line[start:idx].strip()
                if token:
                    parts.append(token)
                start = idx + 1
        tail = line[start:].strip()
        if tail:
            parts.append(tail)
    return parts


def _iter_raw_tokens(raw_touches: Any) -> list[str]:
    if raw_touches is None:
        return []
    if isinstance(raw_touches, str):
        return _split_touch_string(raw_touches)
    if isinstance(raw_touches, (list, tuple, set)):
        out: list[str] = []
        for item in raw_touches:
            out.extend(_iter_raw_tokens(item))
        return out
    return [str(raw_touches)]


def parse_touches(raw_touches: Any, repo_id: str, repo_root: str = "") -> list[NormalizedTouch]:
    """Parse all observed touches shapes into sorted, deduplicated touches."""
    seen: set[NormalizedTouch] = set()
    for raw in _iter_raw_tokens(raw_touches):
        parsed = normalize_touch_token(raw, repo_root=repo_root)
        if parsed is None:
            continue
        pattern, kind = parsed
        seen.add(NormalizedTouch(repo_id=repo_id, pattern=pattern, kind=kind))
    return sorted(seen, key=lambda t: (t.repo_id, t.pattern, t.kind.value))


def _external_files(doc: dict[str, Any]) -> set[tuple[str, str, str, str]]:
    targets = {name.casefold() for name in doc["target_repos"]}
    items = {it["id"]: _iter_raw_tokens(it.get("touches")) for it in doc["items"]}
    if len(items) != len(doc["items"]):
        return set()
    files = set()
    for session in doc["sessions"]:
        shell = session.get("dispatch", {}).get("codex_shell", {})
        for root in shell.get("writable_roots", []):
            if (not root.startswith(("/", "~/")) or ".." in root.split("/")
                    or posixpath.basename(root.rstrip("/")).casefold() not in targets):
                continue
            for item in session["items"]:
                for token in items[item]:
                    path = token.strip()
                    if (path.startswith(root.rstrip("/") + "/") and not path.endswith("/")
                            and ".." not in path.split("/") and not any(c in path for c in _GLOB_CHARS)):
                        files.add((session["id"], item, root, path))
    return files


def verified_target_roots(spec: dict[str, Any], manifest: dict[str, Any]) -> list[str]:
    """Only use explicit files inside that session's own write roots, identical in both inputs."""
    if (not spec.get("target_repos") or spec["target_repos"] != manifest.get("target_repos")
            or spec.get("hardening") != manifest.get("hardening")):
        return []
    try:
        files = _external_files(spec)
        if files and files == _external_files(manifest):
            return sorted({root for _, _, root, _ in files})
    except (AttributeError, KeyError, TypeError):
        return []
    return []


@dataclass(frozen=True)
class _CharMatcher:
    kind: str  # "any" | "lit" | "class"
    lit: str = ""
    negated: bool = False
    ranges: tuple[tuple[int, int], ...] = ()

    def matches_ord(self, code: int) -> bool:
        if self.kind == "any":
            return True
        if self.kind == "lit":
            return code == ord(self.lit)
        in_ranges = any(lo <= code <= hi for lo, hi in self.ranges)
        return (not in_ranges) if self.negated else in_ranges


def _parse_char_class(pattern: str, start: int) -> tuple[_CharMatcher, int] | None:
    n = len(pattern)
    idx = start + 1
    if idx >= n:
        return None
    negated = pattern[idx] in ("!", "^")
    if negated:
        idx += 1
    ranges: list[tuple[int, int]] = []
    first = True
    while idx < n:
        if pattern[idx] == "]" and not first:
            return _CharMatcher("class", negated=negated, ranges=tuple(ranges)), idx + 1
        first = False
        ch = pattern[idx]
        if idx + 2 < n and pattern[idx + 1] == "-" and pattern[idx + 2] != "]":
            lo, hi = ord(ch), ord(pattern[idx + 2])
            ranges.append((min(lo, hi), max(lo, hi)))
            idx += 3
        else:
            code = ord(ch)
            ranges.append((code, code))
            idx += 1
    return None


def _pos_class_intersects_neg(pos: _CharMatcher, neg: _CharMatcher) -> bool:
    for lo, hi in pos.ranges:
        for code in range(lo, hi + 1):
            if neg.matches_ord(code):
                return True
    return False


def _matchers_intersect(a: _CharMatcher, b: _CharMatcher) -> bool:
    if a.kind == "any" or b.kind == "any":
        return True
    if a.kind == "lit" and b.kind == "lit":
        return a.lit == b.lit
    if a.kind == "lit":
        return b.matches_ord(ord(a.lit))
    if b.kind == "lit":
        return a.matches_ord(ord(b.lit))
    if a.negated and b.negated:
        return True
    if a.negated:
        return _pos_class_intersects_neg(b, a)
    if b.negated:
        return _pos_class_intersects_neg(a, b)
    return any(lo1 <= hi2 and lo2 <= hi1 for lo1, hi1 in a.ranges for lo2, hi2 in b.ranges)


@dataclass
class _Nfa:
    transitions: list[list[tuple[_CharMatcher, int]]]
    epsilons: list[list[int]]
    accept: int


def _compile_glob_nfa(pattern: str) -> _Nfa:
    trans: list[list[tuple[_CharMatcher, int]]] = [[]]
    eps: list[list[int]] = [[]]
    any_m = _CharMatcher("any")

    def _new_state() -> int:
        trans.append([])
        eps.append([])
        return len(trans) - 1

    cur = 0
    i, n = 0, len(pattern)
    while i < n:
        if pattern[i : i + 4] == "/**/":
            slash_s = _new_state()
            trans[cur].append((_CharMatcher("lit", "/"), slash_s))
            mid_s, end_s = _new_state(), _new_state()
            eps[slash_s].extend((mid_s, end_s))
            trans[mid_s].append((any_m, mid_s))
            trans[mid_s].append((_CharMatcher("lit", "/"), end_s))
            cur = end_s
            i += 4
        elif pattern[i : i + 3] == "**/" and (i == 0 or pattern[i - 1] == "/"):
            mid_s, end_s = _new_state(), _new_state()
            eps[cur].extend((mid_s, end_s))
            trans[mid_s].append((any_m, mid_s))
            trans[mid_s].append((_CharMatcher("lit", "/"), end_s))
            cur = end_s
            i += 3
        elif pattern[i] == "*":
            while i + 1 < n and pattern[i + 1] == "*":
                i += 1
            nxt = _new_state()
            trans[cur].append((any_m, cur))
            eps[cur].append(nxt)
            cur = nxt
            i += 1
        elif pattern[i] == "?":
            nxt = _new_state()
            trans[cur].append((any_m, nxt))
            cur = nxt
            i += 1
        elif pattern[i] == "[":
            parsed = _parse_char_class(pattern, i)
            nxt = _new_state()
            if parsed is not None:
                matcher, next_i = parsed
                trans[cur].append((matcher, nxt))
                i = next_i
            else:
                trans[cur].append((_CharMatcher("lit", "["), nxt))
                i += 1
            cur = nxt
        else:
            nxt = _new_state()
            trans[cur].append((_CharMatcher("lit", pattern[i]), nxt))
            cur = nxt
            i += 1
    return _Nfa(transitions=trans, epsilons=eps, accept=cur)


def _eps_closure(nfa: _Nfa, state: int) -> frozenset[int]:
    visited = {state}
    stack = [state]
    while stack:
        cur = stack.pop()
        for nxt in nfa.epsilons[cur]:
            if nxt not in visited:
                visited.add(nxt)
                stack.append(nxt)
    return frozenset(visited)


def _enqueue_pairs(
    s1_set: frozenset[int],
    s2_set: frozenset[int],
    visited: set[tuple[int, int]],
    queue: deque[tuple[int, int]],
) -> None:
    for e1 in s1_set:
        for e2 in s2_set:
            pair = (e1, e2)
            if pair not in visited:
                visited.add(pair)
                queue.append(pair)


def _nfa_intersects(a: _Nfa, b: _Nfa) -> bool:
    eps_a = [_eps_closure(a, s) for s in range(len(a.transitions))]
    eps_b = [_eps_closure(b, s) for s in range(len(b.transitions))]
    visited: set[tuple[int, int]] = set()
    queue: deque[tuple[int, int]] = deque()
    _enqueue_pairs(eps_a[0], eps_b[0], visited, queue)
    while queue:
        s1, s2 = queue.popleft()
        if s1 == a.accept and s2 == b.accept:
            return True
        if len(visited) > _NFA_PAIR_LIMIT:
            return True
        for m1, n1 in a.transitions[s1]:
            for m2, n2 in b.transitions[s2]:
                if _matchers_intersect(m1, m2):
                    _enqueue_pairs(eps_a[n1], eps_b[n2], visited, queue)
    return False


def _to_glob_pattern(touch: NormalizedTouch) -> str:
    if touch.kind == TouchKind.DIR_PREFIX:
        return f"{touch.pattern}*"
    if touch.kind == TouchKind.GLOB and touch.pattern.endswith("/"):
        return f"{touch.pattern}*"
    return touch.pattern


def touches_overlap(a: NormalizedTouch, b: NormalizedTouch) -> bool:
    """Return True if two touches in the same repo can cover a common path."""
    if a.repo_id != b.repo_id:
        return False
    if a.kind == TouchKind.EXACT and b.kind == TouchKind.EXACT:
        return a.pattern == b.pattern
    if a.kind == TouchKind.DIR_PREFIX and b.kind == TouchKind.DIR_PREFIX:
        return a.pattern.startswith(b.pattern) or b.pattern.startswith(a.pattern)
    if a.kind == TouchKind.EXACT and b.kind == TouchKind.DIR_PREFIX:
        return a.pattern.startswith(b.pattern) or f"{a.pattern}/" == b.pattern
    if a.kind == TouchKind.DIR_PREFIX and b.kind == TouchKind.EXACT:
        return b.pattern.startswith(a.pattern) or f"{b.pattern}/" == a.pattern
    return _nfa_intersects(_compile_glob_nfa(_to_glob_pattern(a)), _compile_glob_nfa(_to_glob_pattern(b)))


def find_overlapping_touches(
    touches_a: Sequence[NormalizedTouch],
    touches_b: Sequence[NormalizedTouch],
) -> list[str]:
    """Return sorted human-readable overlap labels between two touch lists."""
    overlaps: set[str] = set()
    for ta in touches_a:
        for tb in touches_b:
            if touches_overlap(ta, tb):
                if ta.pattern == tb.pattern:
                    overlaps.add(ta.pattern)
                else:
                    pair = sorted((ta.pattern, tb.pattern))
                    overlaps.add(f"{pair[0]} <-> {pair[1]}")
    return sorted(overlaps)
