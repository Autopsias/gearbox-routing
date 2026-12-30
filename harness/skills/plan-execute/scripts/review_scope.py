"""Estimate the files a review covers, including an integration's member changes."""

import posixpath
import re

_DIFF_ONLY_REVIEW_PREFIXES = ("llm-review-", "cross-family-review-")
_TOUCH_PLACEHOLDERS = frozenset({"[]", "none", "n/a", "-", "—", "tbd"})
_BAD_TOUCH_RE = re.compile(r"^[(\[]|://|[$<>]")
_FILE_EXT_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]*\.[A-Za-z][A-Za-z0-9]{0,11}$")
_DOTFILE_RE = re.compile(r"^\.[A-Za-z0-9][A-Za-z0-9_.-]*$")
_ROOT_CODE_FILES = frozenset({
    "Makefile", "Dockerfile", "Containerfile", "Jenkinsfile", "Procfile",
    "Vagrantfile", "Justfile", "Brewfile", "Gemfile", "LICENSE", "README",
    "CHANGELOG", "CODEOWNERS", "OWNERS", "AUTHORS", "NOTICE", "COPYING",
})
MAX_SESSION_PROD_FILES = 8
MAX_SESSION_TOTAL_FILES = 12
STACKED_REVIEW_MAX_FILES = 6
HINT_FILES_P90 = 6
_COMPLEX_CLASSES = frozenset({"agentic_build", "deep_reasoning", "linchpin"})


def _is_review_gate(gate):
    return isinstance(gate, str) and (
        gate.startswith(_DIFF_ONLY_REVIEW_PREFIXES) or gate == "adversarial-review"
    )


def _parse_path(raw_tok):
    """Parse one optionally annotated path, without consulting the filesystem."""
    chunks = raw_tok.strip().split(None, 1)
    if not chunks:
        return None
    first = chunks[0]
    has_colon_ann = first.endswith(":") and "://" not in first
    if len(chunks) > 1 and not has_colon_ann and not chunks[1].startswith(("(", "[", "—", "–", "-", ":")):
        return None
    tok = (first[:-1] if has_colon_ann else first).strip("'\"`").replace("\\", "/")
    if not tok or tok.lower().rstrip(".") in _TOUCH_PLACEHOLDERS or _BAD_TOUCH_RE.search(tok):
        return None
    norm = posixpath.normpath(tok)
    if norm in (".", "..") or norm.startswith("../") or (tok.startswith("~") and not norm.startswith("~/")):
        return None
    return norm


def _touch(raw_tok, roots=()):
    """Return (code path, recognized). Only count external writes under explicitly named roots."""
    norm = _parse_path(raw_tok)
    if not norm:
        return None, False
    if norm.startswith(("~", "/")):
        for root in roots:
            if isinstance(root, str) and root and norm.startswith(posixpath.normpath(root).rstrip("/") + "/"):
                return norm, True
        return None, False
    parts = norm.split("/")
    if parts[0] == "_evidence" or (parts[0] == "_plans" and "_evidence" in parts[2:]):
        return None, True
    if "/" in norm or _FILE_EXT_RE.match(norm) or _DOTFILE_RE.match(norm) or norm in _ROOT_CODE_FILES:
        return norm, True
    return None, False


def _is_code_touch_token(raw_tok):
    """The local diff-only gate must still require repo-relative code."""
    return _touch(raw_tok)[0] is not None


def _session_scope(session, items_by_id):
    """Count each item's code paths. An empty list or evidence-only declaration is explicit."""
    shell = (session.get("dispatch") or {}).get("codex_shell") or {}
    roots = shell.get("writable_roots") or []
    ids = session.get("items") or []
    paths = []
    missing = not ids and not (session.get("dispatch") or {}).get("integrates_group")
    for iid in ids:
        raw = (items_by_id.get(iid) or {}).get("touches")
        if raw == []:
            continue
        tokens = [t for t in raw if isinstance(t, str)] if isinstance(raw, (list, tuple)) \
            else (re.split(r"[,;\n]", raw) if isinstance(raw, str) else [])
        parsed = [_touch(t, roots) for t in tokens if t.strip()]
        paths.extend(p for p, _ in parsed if p)
        if not parsed or not all(recognized for _, recognized in parsed):
            missing = True
    return paths, missing


def _session_touch_paths(session, items_by_id):
    return _session_scope(session, items_by_id)[0]


def _is_tests_or_docs(path):
    low = path.lower()
    return low in ("tests", "docs") or low.startswith(("tests/", "docs/"))


def _production_count(paths):
    # Gearbox puts pytest modules beside their source. They still count toward total review size.
    return sum(not _is_tests_or_docs(p) and not re.fullmatch(r"test_.*\.py|.*_test\.py", posixpath.basename(p)) for p in paths)


def _oversized(paths):
    return len(paths) > MAX_SESSION_TOTAL_FILES or _production_count(paths) > MAX_SESSION_PROD_FILES


def _needs_scope(session):
    dispatch = session.get("dispatch") or {}
    return (dispatch.get("parallel_group") or dispatch.get("integrates_group")
            or (session.get("task_class") or "").lower() in _COMPLEX_CLASSES)


def _split_groups(member_paths, own):
    """Serial batches in declaration order. Reserve the integration's own edits in each estimate."""
    groups, batch, paths = [], [], set(own)
    for sid, changes in member_paths:
        if _oversized(changes | own):
            return []  # Splitting the group cannot bound this member's own work.
        if _oversized(paths | changes):
            groups.append(batch)
            batch, paths = [], set(own)
        batch.append(sid)
        paths.update(changes)
    return [*groups, batch] if groups else []


def review_members(sessions, session):
    """Include the original integration's whole sequence when reviewing a split."""
    group = (session.get("dispatch") or {}).get("integrates_group")
    if "review_from" not in session:
        return [s for s in sessions if group and (s.get("dispatch") or {}).get("parallel_group") == group]
    start = session["review_from"]
    by_id = {s["id"]: s for s in sessions}
    if not group or session.get("review_scope") or not isinstance(start, str) or start == session["id"]:
        raise ValueError(f"{session['id']}.review_from requires an unscoped integration and an earlier integration")
    first = (by_id.get(start, {}).get("dispatch") or {}).get("integrates_group")
    pending = list(session["dispatch"].get("depends_on") or [])
    seen = set()
    while pending:
        sid = pending.pop()
        if sid in seen:
            continue
        seen.add(sid)
        if sid != start:
            pending.extend((by_id[sid].get("dispatch") or {}).get("depends_on") or [])
    if not first or start not in seen:
        raise ValueError(f"{session['id']}.review_from must name an upstream integration")
    return [s for s in sessions if s["id"] in seen or (s.get("dispatch") or {}).get("parallel_group") == first]


def preview(manifest, session_id, *, actual_paths=None):
    """Read-only. Existing sessions retain their verification policy even when oversized."""
    sessions = manifest.get("sessions") or []
    session = next(s for s in sessions if s["id"] == session_id)
    items = {it["id"]: it for it in manifest.get("items") or []}
    phases = {p["id"]: p for p in manifest.get("phases") or [] if isinstance(p, dict) and p.get("id")}
    phase = phases.get(session.get("phase")) or {}
    verify = {**(phase.get("verify") or {}), **(session.get("verify") or {})}
    reviews = [g for g in verify.get("gates") or [] if _is_review_gate(g)]
    members = review_members(sessions, session)
    paths, missing, own, member_paths = set(), [], set(), []
    for s in [*members, session]:
        owned, incomplete = _session_scope(s, items)
        if s is session:
            own.update(owned)
        else:
            member_paths.append((s["id"], set(owned)))
        paths.update(owned)
        if incomplete and not s.get("acceptance_review") and _needs_scope(s):
            missing.append(s["id"])
    oversized = _oversized(paths)
    result = {
        "declared_files": len(paths), "production_files": _production_count(paths),
        "review_gates": reviews, "missing_sessions": missing, "oversized": oversized,
        "split_groups": _split_groups(member_paths, own) if oversized and member_paths and not missing else [],
        "stacked_reviews": len(reviews) > 1 and len(paths) > STACKED_REVIEW_MAX_FILES,
    }
    if "review_from" in session:
        result.update(review_from=session["review_from"], split_groups=[])
    if session.get("review_size_reason"):
        result["review_size_reason"] = session["review_size_reason"]
    if actual_paths is not None:
        actual = set(actual_paths)
        result.update(actual_files=len(actual), actual_oversized=_oversized(actual),
                      actual_stacked_reviews=len(reviews) > 1 and len(actual) > STACKED_REVIEW_MAX_FILES)
    return result
