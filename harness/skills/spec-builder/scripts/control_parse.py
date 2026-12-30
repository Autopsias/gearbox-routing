#!/usr/bin/env python3
"""Parse an endeavour directory into structured state for CONTROL.html (U45 v1)."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from _check_doc_plan_a import is_target_blocking_current, parse_oq_meta, resolve_doc_template

NORTHWIND_RE = re.compile(r"\bNorthwind\b|northwind\\.example|\bInternal\b")
REQ_RE = re.compile(r"^-\s+([A-Z][A-Z0-9]*(?:-[A-Z][A-Z0-9]*)*-?\d+):\s+(.+)$")
OQ_RE = re.compile(r"^-\s+((?:E\d+-)?OQ-?\d+):\s+(.+)$")
PLAN_RE = re.compile(r"^-\s+(P\d+):\s+(.+?)(?:\s+—\s+covers:\s+(.+?))?\s+—\s+status:\s+(.+)$")
RESULT_RE = re.compile(r"^-\s+([A-Z][A-Z0-9]*(?:-[A-Z][A-Z0-9]*)*-?\d+):\s+(ACHIEVED|GAP|NEVER CHECKED)\s+—\s+(\d{4}-\d{2}-\d{2})\s+—\s+(\S+)\s+—\s+evidence:\s+(.+)$")
LOG_RE = re.compile(r"^##\s+(L\d+)\s+·\s+(\d{4}-\d{2}-\d{2})\s+·\s+([a-z0-9-]+)\s+·\s+([a-z0-9-]+|-)\s+·\s+(answer|accept|correct|import|idea)\s*$")
HELD_RE = re.compile(r"\b(?:held|hold|blocked|needs_changes|needs-changes|fail|failed)\b", re.I)
MARKER_RE = re.compile(r"\s*(?:\[[LS]\d+\]|\[ASSUMPTION\])+")

def _is_contained(path: Path, root: Path) -> bool:
    try:
        return path.resolve().is_relative_to(root.resolve())
    except OSError:
        return False

def _safe_file(path: Path, root: Path) -> bool:
    return path.is_file() and _is_contained(path, root)
def _safe_dir(path: Path, root: Path) -> bool:
    return path.is_dir() and _is_contained(path, root)
def _rel_posix(path: Path, root: Path) -> str:
    return path.resolve().relative_to(root.resolve()).as_posix()
def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
def _clean(text: str) -> str:
    return MARKER_RE.sub("", text).strip()

def _sha12(path: Path, extra: str = "") -> str:
    try:
        return hashlib.sha256(path.read_bytes() + extra.encode("utf-8")).hexdigest()[:12]
    except OSError:
        return "000000000000"
def _record_source(sources: list[dict[str, str]], path: Path, root: Path, *, extra: str = "", label: str = "") -> None:
    if _safe_file(path, root):
        rel = label or _rel_posix(path, root)
        if not any(s["path"] == rel for s in sources):
            sources.append({"path": rel, "sha": _sha12(path, extra)})
def _read_text(path: Path, root: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace") if _safe_file(path, root) else None
    except OSError:
        return None
def _read_json(path: Path, root: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if _safe_file(path, root) else {}
        return data if isinstance(data, dict) else {}
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {}

def parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, text
    meta: dict[str, Any] = {}
    last_key: str | None = None
    for idx in range(1, len(lines)):
        line = lines[idx]
        if line.strip() == "---":
            return meta, "\n".join(lines[idx + 1 :])
        m = re.match(r"^([A-Za-z0-9_-]+):\s*(.*)$", line)
        if m:
            last_key, val = m.group(1), m.group(2).strip()
            meta[last_key] = [x.strip().strip("\"'") for x in val[1:-1].split(",") if x.strip()] if (val.startswith("[") and val.endswith("]")) else (val.strip("\"'") if val else [])
        elif last_key and re.match(r"^\s+-\s+(.+)$", line):
            item = re.sub(r"^\s+-\s+", "", line).strip().strip("\"'")
            meta[last_key] = (meta[last_key] if isinstance(meta.get(last_key), list) else []) + [item]
    return {}, text

def parse_sections(body: str) -> dict[str, str]:
    sections: dict[str, list[str]] = {"_preamble": []}
    cur = "_preamble"
    for line in body.splitlines():
        m = re.match(r"^##\s+(.+?)\s*$", line)
        if m:
            cur = _slug(m.group(1))
            sections.setdefault(cur, [])
        else:
            sections.setdefault(cur, []).append(line)
    return {k: "\n".join(v).strip() for k, v in sections.items()}

def _parse_okrs(body: str) -> list[dict[str, str]]:
    rows = [[x.strip() for x in ln.strip().strip("|").split("|")] for ln in body.splitlines() if ln.strip().startswith("|")]
    return [{"id": c[0], "metric": c[1], "unit": c[2], "today": c[3], "passable": c[4], "good": c[5], "excellent": c[6]} for c in rows if len(c) >= 7 and c[0].startswith("OKR-")]

def _parse_oqs(section_text: str, source_rel: str, doc_stem: str = "") -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    cur_tpl = resolve_doc_template(source_rel, doc_stem)
    for raw in section_text.splitlines():
        m = OQ_RE.match(raw.strip())
        if not m:
            continue
        oq_id, rest = m.group(1), m.group(2).strip()
        if re.match(r"^closed by L\d+", rest, re.I):
            items.append({"id": oq_id, "text": rest, "owner": "", "blocks": "", "status": "closed", "source": source_rel})
            continue
        meta = parse_oq_meta(rest)
        is_blk = meta["legacy_blocking"] or (meta["has_any_blocks"] and any(is_target_blocking_current(t, cur_tpl) for t in meta["blocks_targets"]))
        text = _clean(re.split(r"\s+—\s+(?:owner\s*:|blocks\s*:|blocking\b)", rest, maxsplit=1, flags=re.I)[0])
        items.append({"id": oq_id, "text": text, "owner": meta["owner"] or "", "blocks": ", ".join(b for b in meta["blocks_targets"] if b), "status": "blocking" if is_blk else "open", "source": source_rel})
    return items

def _parse_log(log_path: Path, root: Path) -> list[dict[str, str]]:
    raw = _read_text(log_path, root)
    if raw is None:
        return []
    entries: list[dict[str, str]] = []
    cur: dict[str, str] | None = None
    for line in raw.splitlines():
        m = LOG_RE.match(line.strip())
        if m:
            if cur:
                entries.append(cur)
            cur = {"id": m.group(1), "date": m.group(2), "doc": m.group(3), "section": m.group(4), "kind": m.group(5), "summary": ""}
        elif cur and line.startswith(("A:", "Q:", "P:")) and (not cur["summary"] or line.startswith("A:")):
            cur["summary"] = line.split(":", 1)[1].strip().strip('"')
    if cur:
        entries.append(cur)
    return entries

def _parse_reviews(root: Path, sources: list[dict[str, str]]) -> list[dict[str, Any]]:
    rdir = root / "docs" / "spec" / "review"
    rdir = rdir if rdir.is_dir() else (root / "review")
    if not _safe_dir(rdir, root):
        return []
    items: list[dict[str, Any]] = []
    for p in sorted(rdir.iterdir()):
        if not _safe_file(p, root) or p.suffix.lower() not in (".md", ".json"):
            continue
        rel = _rel_posix(p, root)
        _record_source(sources, p, root)
        if p.suffix.lower() == ".json":
            meta = _read_json(p, root)
            status = str(meta.get("verdict") or meta.get("status") or "").strip().lower()
            hval = meta.get("held")
            hmsg = str(hval[0]) if isinstance(hval, list) and hval else ""
            is_held, summary = bool(HELD_RE.search(status) or hval), str(meta.get("summary") or meta.get("reason") or hmsg or status or "reviewed")
        else:
            meta, body = parse_frontmatter(_read_text(p, root) or "")
            status = str(meta.get("status") or meta.get("verdict") or "").strip().lower()
            held = [_clean(ln.lstrip("-*# ").strip()) for ln in body.splitlines() if ln.strip() and re.search(r"\b(?:HELD|HOLD|Held decision)\b", ln)]
            is_held, summary = bool(HELD_RE.search(status) or held), (held[0] if held else (status or "reviewed"))
        items.append({"id": _slug(p.stem), "title": str(meta.get("title") or p.stem.replace("-", " ").title()), "path": rel, "held": is_held, "summary": summary})
    return items

def _spec_ref_matches(spec_ref: Any, folder: Path, root: Path, spec_folder: str) -> bool:
    if not isinstance(spec_ref, dict) or not spec_ref.get("path"):
        return True
    raw = str(spec_ref["path"]).strip().replace("\\", "/")
    if not raw:
        return True
    local_spec, ref_p = root / "SPEC.md", Path(raw)
    if ref_p.is_absolute():
        return ref_p.resolve() == local_spec
    bases = [folder, root, root.parent]
    sf = spec_folder.strip().replace("\\", "/")
    if sf and sf != "." and not Path(sf).is_absolute():
        bases.extend(anc for anc in root.parents if (anc / sf).resolve() == root)
    return any((base / ref_p).resolve() == local_spec for base in bases)

def _session_stats(sess_list: Any, sess_map: dict[str, Any]) -> tuple[int, int, list[str], list[str]]:
    active = [str(s["id"]) if isinstance(s, dict) and s.get("id") else str(s) for s in sess_list if (isinstance(s, dict) and s.get("id")) or isinstance(s, str)] if isinstance(sess_list, list) else []
    scoped = {k: sess_map[k] for k in active if k in sess_map} if active else sess_map
    total = len(active) if active else len(scoped)
    done_n = sum(1 for v in scoped.values() if isinstance(v, dict) and str(v.get("status", "")).lower() in ("done", "completed"))
    run_ids = [k for k, v in scoped.items() if isinstance(v, dict) and str(v.get("status", "")).lower() in ("running", "in_progress")]
    blk_ids = [k for k, v in scoped.items() if isinstance(v, dict) and str(v.get("status", "")).lower() in ("blocked", "failed", "halted")]
    return total, done_n, run_ids, blk_ids

def _parse_plan_folder(folder: Path, root: Path, spec_folder: str, sources: list[dict[str, str]]) -> dict[str, Any] | None:
    if not _safe_dir(folder, root):
        return None
    mp, sp, rp = folder / "manifest.json", folder / "spec.json", folder / "run_state.json"
    manifest, spec_js = _read_json(mp, root), _read_json(sp, root)
    if not manifest and not spec_js:
        return None
    spec_ref = spec_js.get("spec_ref") or manifest.get("spec_ref")
    if not _spec_ref_matches(spec_ref, folder, root, spec_folder):
        return None
    has_rs = _safe_file(rp, root)
    run_state = _read_json(rp, root) if has_rs else {}
    raw_sess = run_state.get("sessions")
    total, done_n, run_ids, blk_ids = _session_stats(manifest.get("sessions") or spec_js.get("sessions") or [], raw_sess if isinstance(raw_sess, dict) else {})
    cdir = folder / "_closeouts"
    cfiles = [p for p in sorted(cdir.iterdir()) if _safe_file(p, root)] if _safe_dir(cdir, root) else []
    efiles = [(n, folder / n) for n in ("GRILL-LOG.md", "HARDEN_REPORT.md", "control_notes.json") if _safe_file(folder / n, root)]
    for p in (mp, sp, rp, *cfiles, *(ep for _, ep in efiles)):
        _record_source(sources, p, root)
    extras = {n: _rel_posix(ep, root) for n, ep in efiles}
    status = "planned" if not has_rs else ("blocked" if blk_ids else ("done" if total and done_n >= total else ("running" if run_ids or done_n > 0 else "planned")))
    pid = str(spec_ref.get("plan", "") if isinstance(spec_ref, dict) else "") or folder.name
    return {
        "id": pid, "title": str(manifest.get("title") or spec_js.get("title") or folder.name),
        "folder": _rel_posix(folder, root), "status": status, "has_run_state": has_rs,
        "total_sessions": total, "done_sessions": done_n, "running_sessions": run_ids, "blocked_sessions": blk_ids,
        "closeouts": [_rel_posix(p, root) for p in cfiles], "extras": extras,
        "notes": _read_json(folder / "control_notes.json", root) if "control_notes.json" in extras else {}, "covers": [],
    }

def _discover_plans(root: Path, spec_plans: list[dict[str, Any]], spec_folder: str, sources: list[dict[str, str]]) -> list[dict[str, Any]]:
    by_folder, ordered = {}, []
    for sp in spec_plans:
        frel = sp.get("folder", "")
        parsed = _parse_plan_folder(root / frel, root, spec_folder, sources) if frel else None
        if parsed:
            parsed.update({"id": sp["id"], "title": sp["title"] or parsed["title"], "covers": sp["covers"]})
            if sp["status"] in ("done", "blocked") and not parsed["has_run_state"]:
                parsed["status"] = sp["status"]
            by_folder[parsed["folder"]] = parsed
            ordered.append(parsed)
        else:
            ordered.append({"id": sp["id"], "title": sp["title"], "folder": "", "status": sp["status"], "has_run_state": False, "total_sessions": 0, "done_sessions": 0, "running_sessions": [], "blocked_sessions": [], "closeouts": [], "extras": {}, "notes": {}, "covers": sp["covers"]})
    for mpath in sorted(root.glob("*plans/*/manifest.json")):
        folder = mpath.parent
        if not _safe_dir(folder, root) or _rel_posix(folder, root) in by_folder:
            continue
        parsed = _parse_plan_folder(folder, root, spec_folder, sources)
        if not parsed:
            continue
        thin_idx = next((i for i, p in enumerate(ordered) if not p["folder"] and p["id"] == parsed["id"]), None)
        if thin_idx is not None:
            thin = ordered[thin_idx]
            parsed["covers"] = parsed["covers"] or thin["covers"]
            if thin["status"] in ("done", "blocked") and not parsed["has_run_state"]:
                parsed["status"] = thin["status"]
            ordered[thin_idx] = parsed
        else:
            ordered.append(parsed)
        by_folder[parsed["folder"]] = parsed
    return ordered

def detect_brand(brand_arg: str, endeavour_dir: Path, corpus: str) -> str:
    return brand_arg if brand_arg in ("northwind", "neutral") else ("northwind" if (NORTHWIND_RE.search(endeavour_dir.name) or NORTHWIND_RE.search(corpus)) else "neutral")

def parse_endeavour(endeavour_dir: Path, brand_arg: str = "auto") -> dict[str, Any]:
    root = endeavour_dir.resolve()
    sources, corpus, spec_p = [], [], root / "SPEC.md"
    raw_spec = _read_text(spec_p, root)
    has_spec, spec_fm, spec_sec = (raw_spec is not None), {}, {}
    if raw_spec is not None:
        corpus.append(raw_spec)
        _record_source(sources, spec_p, root, extra=f"mtime={spec_p.stat().st_mtime_ns}")
        spec_fm, body = parse_frontmatter(raw_spec)
        spec_sec = parse_sections(body)
    docs, okrs, oqs = [], [], {(o["source"], o["id"]): o for o in _parse_oqs(spec_sec.get("open-questions", ""), "SPEC.md", str(spec_fm.get("template") or ""))}
    spec_dir = root / "docs" / "spec"
    cands = [p for p in (root / "VISION.md", root / "STRATEGY.md") if _safe_file(p, root)]
    if _safe_dir(spec_dir, root):
        cands.extend(sorted(p for p in spec_dir.glob("*.md") if p.name != "log.md"))
        if _safe_dir(spec_dir / "research", root):
            cands.extend(sorted((spec_dir / "research").glob("*.md")))
    mtimes = [spec_p.stat().st_mtime] if has_spec else []
    for p in cands:
        raw = _read_text(p, root)
        if raw is None:
            continue
        rel = _rel_posix(p, root)
        corpus.append(raw)
        _record_source(sources, p, root, extra=f"mtime={p.stat().st_mtime_ns}")
        mtimes.append(p.stat().st_mtime)
        fm, body = parse_frontmatter(raw)
        secs = parse_sections(body)
        okrs.extend(_parse_okrs(secs.get("okrs", "")))
        for oq in _parse_oqs(secs.get("open-questions", ""), rel, str(fm.get("template") or "")):
            oqs.setdefault((oq["source"], oq["id"]), oq)
        docs.append({"path": rel, "title": str(fm.get("title") or p.stem), "template": str(fm.get("template") or p.stem), "status": str(fm.get("status") or ("final" if p.name in ("VISION.md", "STRATEGY.md") else "draft")), "updated": str(fm.get("updated") or "")})
    vdir = spec_dir / "views"
    vfiles = [v for v in sorted(vdir.iterdir()) if _safe_file(v, root)] if _safe_dir(vdir, root) else []
    views = [{"path": v.relative_to(root).as_posix(), "name": v.name, "mtime": str(v.stat().st_mtime)} for v in vfiles]
    views_status = "missing" if not views else ("stale" if any(float(v["mtime"]) < (max(mtimes) if mtimes else 0.0) for v in views) else "current")
    reqs = [{"id": m.group(1), "text": _clean(m.group(2)), "withdrawn": "WITHDRAWN" in m.group(2)} for ln in spec_sec.get("requirements", "").splitlines() if (m := REQ_RE.match(ln.strip()))]
    asks = [{"id": m.group(1), "text": _clean(m.group(2))} for ln in spec_sec.get("asks", "").splitlines() if (m := REQ_RE.match(ln.strip()))]
    results = {m.group(1): {"id": m.group(1), "status": m.group(2), "date": m.group(3), "folder": m.group(4), "evidence": m.group(5)} for ln in spec_sec.get("results", "").splitlines() if (m := RESULT_RE.match(ln.strip()))}
    spec_plans = [{"id": m.group(1), "title": m.group(2).strip(), "covers": [c.strip() for c in (m.group(3) or "").split(",") if c.strip()], "status": m.group(4).strip().split(None, 1)[0].lower(), "folder": (m.group(4).strip().split(None, 1)[1].strip().rstrip("/") if len(m.group(4).strip().split(None, 1)) > 1 else "")} for ln in spec_sec.get("plans", "").splitlines() if (m := PLAN_RE.match(ln.strip()))]
    plans = _discover_plans(root, spec_plans, str(spec_fm.get("folder") or "."), sources)
    reviews = _parse_reviews(root, sources)
    for v in vfiles:
        _record_source(sources, v, root, label=v.relative_to(root).as_posix(), extra=f"name={v.name}|mtime={v.stat().st_mtime_ns}")
    log_p, notes_p = spec_dir / "log.md", root / "control_notes.json"
    _record_source(sources, log_p, root)
    _record_source(sources, notes_p, root)
    return {
        "title": str(spec_fm.get("endeavour") or root.name.replace("-", " ").replace("_", " ").title()),
        "updated": str(spec_fm.get("updated") or ""), "has_spec": has_spec,
        "brand": detect_brand(brand_arg, root, "\n".join(corpus)), "brand_arg": brand_arg,
        "outcome": _clean(spec_sec.get("outcome", "")), "asks": asks, "requirements": reqs,
        "okrs": okrs, "open_questions": list(oqs.values()), "plans": plans, "results": results,
        "docs": docs, "views": views, "views_status": views_status, "reviews": reviews,
        "log_entries": _parse_log(log_p, root), "notes": _read_json(notes_p, root), "sources": sources,
    }
