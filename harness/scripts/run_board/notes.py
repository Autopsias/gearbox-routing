"""Relevant project notes for a coordinator run: at most five rows, 400 characters each.

All tabs share one coordinator input, so only notes from ALLOWED_PROJECTS may ever appear.
A project that you do not list, and each new project, is excluded before its folder is read.

ON stays False unless measurement in note_cases.py clears the bar on held-out newer cases
(>= 50% hit in top 5 for a 3-event run, < 10 s and < $0.02 per run).
"""
import collections
import math
import re
import threading
import time
from pathlib import Path

ON = False                              # switched on only when (a) or (b) holds the s03 bar
MAX_ROWS = 5
MAX_CHARS = 400
MODEL = "claude-haiku-5-5"

# Exact project slugs whose memory notes may travel across tabs.
# These names are examples: write your own, and only projects whose notes every tab may see.
ALLOWED_PROJECTS = frozenset({
    "gearbox",
    "your-private-harness",
    "model-eval",
    "example-project",
    "example-bot",
})

_PRIVATE_HINTS = (
    "your-workspace",
    "example_app",
    "example-notes",
    "example-service",
    "example-transcripts",
    "your-vault-cos",
)
_PROJECT_DIR_RE = re.compile(
    r"^(?:-Users-[^-]+-(?:DeveloperFolder-|CoworkWorkspaces-)?)?([A-Za-z0-9_.-]+)$"
)
_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)]+\.md)\)")
_TOK_RE = re.compile(r"[a-z0-9]{2,}")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_MD_MARK_RE = re.compile(r"[#*`_~]+")
_SENT_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")
_STOP = frozenset(
    "the and for that this with from are was has have not you your its his her they then "
    "when what which will can but all one two out per run now new must may into also only "
    "after before than their there been does done said tell owner tab session message reply "
    "check prove proof python3 claude scripts coordinator uds just make like some them "
    "here were would could should about where while need want let see look file files "
    "read write edit code work".split()
)

_LOCK = threading.Lock()
_CACHE: dict[Path, dict] = {}


def allowed_project(dirname: str) -> str | None:
    """Return the canonical allowed project slug for a ~/.claude/projects/<dir> name, else None."""
    if not dirname or "/" in dirname or "\\" in dirname or ".." in dirname:
        return None
    match = _PROJECT_DIR_RE.match(dirname)
    if not match:
        return None
    slug = match.group(1).lower()
    return slug if slug in ALLOWED_PROJECTS else None


def tab_project(text: str) -> str | None:
    """Best-effort allowed project slug from a tab's cwd, project dir, or name; None for private/unknown."""
    low = str(text or "").lower()
    if any(priv in low for priv in _PRIVATE_HINTS):
        return None
    for slug in sorted(ALLOWED_PROJECTS, key=len, reverse=True):
        if re.search(r"(?:^|[-_/\s])" + re.escape(slug) + r"(?:$|[-_/\s])", low):
            return slug
    return None


def project_family(project: str | None) -> str | None:
    """Group closely related gearbox repositories for same-project boosting."""
    if not project:
        return None
    if project in ("your-private-harness", "gearbox", "model-eval"):
        return "gearbox"
    return project


def tokens(text: str) -> list[str]:
    """Lowercased alphanumeric word tokens with stop words removed."""
    return [w for w in _TOK_RE.findall(str(text or "").lower()) if w not in _STOP]


def _clean_line(text: str) -> str:
    """Single printable line with markdown markup simplified and control chars removed."""
    plain = _MD_LINK_RE.sub(r"\1", str(text or ""))
    plain = _MD_MARK_RE.sub(" ", plain)
    printable = "".join(c if c.isprintable() else " " for c in plain)
    return " ".join(printable.split())


def _split_frontmatter(text: str) -> tuple[str, str]:
    """Return (frontmatter, body) for a markdown note."""
    if not text.startswith("---"):
        return "", text
    parts = text.split("---", 2)
    return (parts[1], parts[2]) if len(parts) == 3 else ("", text)


def _first_line(body: str) -> str:
    for raw in body.split("\n"):
        cleaned = _clean_line(raw)
        if len(cleaned) >= 12:
            return cleaned
    return _clean_line(body)


def _parse_note(path: Path, project: str, mtime: float, text: str) -> dict:
    fm, body = _split_frontmatter(text)
    desc_m = re.search(r"^description:\s*(.+)", fm, re.M)
    name_m = re.search(r"^name:\s*(.+)", fm, re.M)
    name = _clean_line(name_m.group(1)) if name_m else path.stem
    desc = _clean_line(desc_m.group(1)) if desc_m else _first_line(body)
    return {
        "path": path,
        "file_stem": path.stem,
        "project": project,
        "projects": {project},
        "name": name or path.stem,
        "mtime": mtime,
        "text": text,
        "body": body,
        "desc": desc,
        "in_index": set(),
        "index_line": "",
        "head_c": collections.Counter(),
        "body_c": collections.Counter(tokens(body)),
    }


def _scan_allowed(home: Path) -> tuple[list[tuple[Path, str, int, int, float]], list[tuple[Path, str, int, int]]]:
    """Stat only allowed project memory folders; private and unknown folders are never opened."""
    root = home / ".claude" / "projects"
    if not root.is_dir():
        return [], []
    note_stats, idx_stats = [], []
    try:
        entries = sorted(root.iterdir(), key=lambda p: p.name)
    except OSError:
        return [], []
    for proj_dir in entries:
        if proj_dir.is_symlink():
            continue
        proj = allowed_project(proj_dir.name)
        if not proj:
            continue
        mem_dir = proj_dir / "memory"
        if mem_dir.is_symlink() or not mem_dir.is_dir():
            continue
        try:
            files = sorted(mem_dir.iterdir(), key=lambda p: p.name)
        except OSError:
            continue
        for md in files:
            if md.is_symlink() or md.suffix != ".md" or not md.is_file():
                continue
            try:
                st = md.lstat()
            except OSError:
                continue
            if md.name == "MEMORY.md":
                idx_stats.append((md, proj, st.st_mtime_ns, st.st_size))
            else:
                note_stats.append((md, proj, st.st_mtime_ns, st.st_size, st.st_mtime))
    note_stats.sort(key=lambda row: (row[4], str(row[0])))
    return note_stats, idx_stats


def _read_cached(path: Path, mtime_ns: int, size: int, prev: dict[Path, tuple[int, int, str]]) -> str | None:
    if path.is_symlink():
        return None
    hit = prev.get(path)
    if hit and hit[0] == mtime_ns and hit[1] == size:
        return hit[2]
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _build_corpus(
    note_stats: list[tuple[Path, str, int, int, float]],
    idx_stats: list[tuple[Path, str, int, int]],
    prev_texts: dict[Path, tuple[int, int, str]],
) -> dict:
    texts: dict[Path, tuple[int, int, str]] = {}
    docs: list[dict] = []
    same: dict[Path, Path] = {}
    by_canon: dict[Path, dict] = {}
    by_name_text: dict[tuple[str, str], Path] = {}

    for path, proj, mtime_ns, size, mtime in note_stats:
        raw = _read_cached(path, mtime_ns, size, prev_texts)
        if raw is None:
            continue
        texts[path] = (mtime_ns, size, raw)
        key = (path.name, raw)
        first = by_name_text.get(key)
        if first is not None:
            same[path] = first
            by_canon[first]["projects"].add(proj)
            continue
        rec = _parse_note(path, proj, mtime, raw)
        docs.append(rec)
        same[path] = path
        by_canon[path] = rec
        by_name_text[key] = path

    index_lines: dict[str, list[tuple[Path, str]]] = collections.defaultdict(list)
    for idx_path, proj, mtime_ns, size in idx_stats:
        raw = _read_cached(idx_path, mtime_ns, size, prev_texts)
        if raw is None:
            continue
        texts[idx_path] = (mtime_ns, size, raw)
        for line in raw.split("\n"):
            match = _LINK_RE.search(line)
            if not match:
                continue
            canon = same.get(idx_path.parent / match.group(2))
            if canon is None or canon not in by_canon:
                continue
            cleaned = _clean_line(line)[:200]
            index_lines[proj].append((canon, cleaned))
            by_canon[canon]["in_index"].add(proj)
            if not by_canon[canon]["index_line"]:
                by_canon[canon]["index_line"] = cleaned

    for rec in docs:
        head_text = "%s %s %s %s" % (rec["file_stem"], rec["name"], rec["desc"], rec["index_line"])
        rec["head_c"] = collections.Counter(tokens(head_text))

    n = len(docs) or 1
    df_h = collections.Counter(w for d in docs for w in d["head_c"])
    df_b = collections.Counter(w for d in docs for w in d["body_c"])
    avg_h = sum(sum(d["head_c"].values()) for d in docs) / n
    avg_b = sum(sum(d["body_c"].values()) for d in docs) / n
    return {
        "docs": docs,
        "same": same,
        "by_canon": by_canon,
        "index_lines": dict(index_lines),
        "df_h": df_h,
        "df_b": df_b,
        "avg_h": avg_h,
        "avg_b": avg_b,
        "texts": texts,
    }


def load_corpus(home: Path | None = None) -> dict:
    """Return the cached allowed-note corpus for `home`, rereading only when a file changed."""
    root = Path(home or Path.home()).resolve()
    note_stats, idx_stats = _scan_allowed(root)
    sig = (
        tuple((p, ns, sz) for p, _, ns, sz, _ in note_stats),
        tuple((p, ns, sz) for p, _, ns, sz in idx_stats),
    )
    with _LOCK:
        cached = _CACHE.get(root)
        if cached and cached["sig"] == sig:
            return cached
        prev_texts = cached["texts"] if cached else {}
    built = _build_corpus(note_stats, idx_stats, prev_texts)
    built["sig"] = sig
    with _LOCK:
        _CACHE[root] = built
    return built


def clear_cache() -> None:
    """Clear the in-memory corpus cache (used by tests)."""
    with _LOCK:
        _CACHE.clear()


def _bm25(qs: set[str], counter: collections.Counter, df: collections.Counter, avg: float, n: int) -> float:
    length = sum(counter.values())
    if not length or not avg:
        return 0.0
    return sum(
        math.log(1.0 + (n - df[w] + 0.5) / (df[w] + 0.5)) * counter[w] * 2.2 / (counter[w] + 1.2 * (0.25 + 0.75 * length / avg))
        for w in qs
        if w in counter
    )


def score_notes(
    corpus: dict,
    tab: str,
    words: str,
    now: float,
    *,
    h_weight: float = 3.0,
    b_weight: float = 1.0,
    same_boost: float = 1000.0,
    idx_boost: float = 1000.0,
    strict_before: bool = False,
) -> list[tuple[float, dict]]:
    """Score allowed notes not younger than `now` for one event. Higher is better."""
    qs = set(tokens(words))
    if not qs:
        return []
    docs = corpus["docs"]
    n = len(docs)
    if not n:
        return []
    tfam = project_family(tab_project(tab))
    df_h, df_b, avg_h, avg_b = corpus["df_h"], corpus["df_b"], corpus["avg_h"], corpus["avg_b"]
    scored = []
    for doc in docs:
        if (doc["mtime"] >= now) if strict_before else (doc["mtime"] > now):
            continue
        word_sc = h_weight * _bm25(qs, doc["head_c"], df_h, avg_h, n) + b_weight * _bm25(qs, doc["body_c"], df_b, avg_b, n)
        if word_sc <= 0.0:
            continue
        sc = word_sc
        if tfam and tfam in {project_family(p) for p in doc["projects"]}:
            sc += same_boost
        if tfam and tfam in {project_family(p) for p in doc["in_index"]}:
            sc += idx_boost
        scored.append((sc, doc))
    scored.sort(key=lambda item: (-item[0], -item[1]["mtime"], item[1]["file_stem"]))
    return scored


def best_sentence(body: str, query_tokens: set[str]) -> str:
    """Pick the sentence in `body` with highest token overlap against `query_tokens`."""
    best, best_sc, fallback = "", -1, ""
    for chunk in _SENT_SPLIT_RE.split(body):
        cleaned = _clean_line(chunk)
        if len(cleaned) < 10:
            continue
        if not fallback:
            fallback = cleaned
        sc = sum(1 for w in set(tokens(cleaned)) if w in query_tokens)
        if sc > best_sc:
            best_sc, best = sc, cleaned
    return best if best_sc > 0 else (fallback or _clean_line(body))


def format_row(note: dict, query_tokens: set[str], limit: int = MAX_CHARS) -> str:
    """Format one note row (project, name, last-change date, description, best sentence) <= `limit` chars."""
    stamp = time.strftime("%Y-%m-%d", time.gmtime(note["mtime"]))
    head = "- [%s] %s (%s): " % (note["project"], note["file_stem"], stamp)
    room = limit - len(head)
    if room <= 0:
        return head[:limit]
    desc = _clean_line(note["desc"])
    sent = best_sentence(note["body"], query_tokens)
    if desc and sent and sent != desc and room > 40:
        desc_room = min(len(desc), room // 2)
        sent_room = room - desc_room - 3
        if sent_room < 20:
            return (head + desc)[:limit]
        row = "%s%s | %s" % (head, desc[:desc_room].rstrip(), sent[:sent_room].rstrip())
        return row[:limit]
    body_part = desc or sent
    return (head + body_part)[:limit]


def round_robin(ranked_lists: list[list[tuple[dict, set[str]]]], limit: int = MAX_ROWS) -> list[tuple[dict, set[str]]]:
    """Take the best unused note from each event in turn until `limit` stand."""
    out: list[tuple[dict, set[str]]] = []
    seen: set[Path] = set()
    pos = [0] * len(ranked_lists)
    while len(out) < limit:
        progressed = False
        for i, items in enumerate(ranked_lists):
            while pos[i] < len(items) and items[pos[i]][0]["path"] in seen:
                pos[i] += 1
            if pos[i] < len(items):
                note, qs = items[pos[i]]
                pos[i] += 1
                seen.add(note["path"])
                out.append((note, qs))
                progressed = True
                if len(out) >= limit:
                    break
        if not progressed:
            break
    return out


def _unpack_event(event) -> tuple[str, str]:
    if isinstance(event, dict):
        tab = str(event.get("project") or event.get("cwd") or event.get("tab") or "")
        words = str(event.get("words") if event.get("words") is not None else event.get("text") or "")
        return tab, words
    if isinstance(event, (tuple, list)) and len(event) >= 2:
        return str(event[0] or ""), str(event[1] or "")
    return "", str(event or "")


def find_rows(events, now: float | None = None, home: Path | None = None) -> list[str]:
    """Core note search independent of the ON switch (at most 5 rows, <= 400 chars each)."""
    if not events:
        return []
    cutoff = time.time() if now is None else float(now)
    corpus = load_corpus(home)
    per_event: list[list[tuple[dict, set[str]]]] = []
    for event in events:
        tab, words = _unpack_event(event)
        qs = set(tokens(words))
        ranked = score_notes(corpus, tab, words, cutoff)
        per_event.append([(doc, qs) for _, doc in ranked])
    chosen = round_robin(per_event, limit=MAX_ROWS)
    return [format_row(note, qs, limit=MAX_CHARS) for note, qs in chosen]


def find(events, now: float | None = None, home: Path | None = None) -> list[str]:
    """Return at most five relevant note rows (<= 400 chars each) for a run, or [] when ON is False."""
    if not ON:
        return []
    return find_rows(events, now=now, home=home)


def search_for_run(found: dict, tabs: list[dict], now: float, home: Path) -> list[str]:
    """Find relevant note rows for a coordinator run; returns [] when ON is False or search fails."""
    if not ON or not found:
        return []
    events = []
    for text in found.values():
        hit = next((t for t in tabs if ("“%s”" % t.get("name", "")) in text), None)
        events.append({"cwd": (hit.get("cwd") or hit.get("name") or "") if hit else "", "words": text})
    try:
        return find(events, now=now, home=home)
    except Exception:  # noqa: BLE001 — a failed search gives a run without notes, never a failed run
        return []
