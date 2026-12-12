"""covers / spec_ref: tie plan items to the requirements of a SPEC.md.

Contract: skills/spec-builder/references/contract.md section 7. Both keys are
optional; a spec with neither builds exactly as before. Warnings never refuse.
"""
import re
import subprocess
import sys
from pathlib import Path

_ID_PAT = r"[A-Z][A-Z0-9]*(?:-[A-Z][A-Z0-9]*)*-?\d+"
ID_RE = re.compile(rf"^{_ID_PAT}$")
_REQ = re.compile(rf"^- ({_ID_PAT}): (WITHDRAWN\b)?")
_PLAN = re.compile(r"^- (P\d+): .*?— covers: (.*?) — status:")
_CANONICAL = re.compile(r"—\s*canonical:\s*(\S+?)(?:#\S*)?(?:\s|$)")
_FROM = re.compile(r"—\s*from:\s*\S+")
_LOG_CITE = re.compile(r"\[L\d+\]")
_EPIC_ID = re.compile(r"^(?:E\d+-|FR-\d+$)")
_EPIC_BULLET_REQ = re.compile(rf"^-\s+(?:\*\*)?({_ID_PAT})(?:\*\*)?\s*:(?:\*\*)?(.*)$")
_EPIC_TABLE_REQ = re.compile(rf"^\|\s*(?:\*\*)?({_ID_PAT})(?:\*\*)?\s*\|(.*)$")
_WITHDRAWN = re.compile(r"^\s*WITHDRAWN\b")


def validate_shape(spec):
    """Raise ValueError on a malformed item.covers or top-level spec_ref."""
    for it in spec.get("items") or []:
        c = it.get("covers") if isinstance(it, dict) else None
        if c is None:
            continue
        if not isinstance(c, list) or not all(isinstance(x, str) and ID_RE.match(x) for x in c):
            raise ValueError(
                f"Item {it.get('id')!r}: 'covers' must be a list of requirement ids "
                f"matching {_ID_PAT}, got {c!r}")
    ref = spec.get("spec_ref")
    if ref is None:
        return
    if (not isinstance(ref, dict) or set(ref) != {"path", "plan"}
            or not all(isinstance(ref[k], str) and ref[k].strip() for k in ref)):
        raise ValueError("'spec_ref' must be an object {\"path\": <SPEC.md path>, \"plan\": \"P<n>\"}, "
                         f"got {ref!r}")


def check(spec):
    """validate_shape, then print each coverage warning to stderr (never refuses)."""
    validate_shape(spec)
    for w in warnings(spec):
        print(f"WARNING: {w}", file=sys.stderr)


def item_covers(it):
    return {"covers": it["covers"]} if "covers" in it else {}


def top(spec):
    return {"spec_ref": spec["spec_ref"]} if spec.get("spec_ref") else {}


def _resolve(path):
    p = Path(path)
    if p.is_absolute():
        return p
    try:
        root = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True,
                              text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        root = "."
    return Path(root) / p


def _iter_section_lines(text):
    """Yield (section_lower, line) outside HTML comments and fenced code blocks."""
    section, fence = "", None
    for ln in re.sub(r"<!--.*?-->", "", text, flags=re.S).splitlines():
        stripped = ln.lstrip()
        if fence is None:
            if stripped.startswith(("```", "~~~")):
                fence = stripped[:3]
                continue
        else:
            if stripped.startswith(fence):
                fence = None
            continue
        if ln.startswith("## "):
            section = ln[3:].strip().lower()
            continue
        yield section, ln


def _parse(text):
    """Requirement lines count only under ## Requirements and plan lines only under ## Plans (a Results or Open
    questions line such as '- R2: NEVER CHECKED' is not a definition), and never inside a code fence or an HTML comment."""
    live, withdrawn, plans, meta = set(), set(), {}, {}
    for section, ln in _iter_section_lines(text):
        m = _REQ.match(ln) if section == "requirements" else None
        if m:
            rid = m.group(1)
            if m.group(2):
                withdrawn.add(rid)
            else:
                live.add(rid)
                cm = _CANONICAL.search(ln)
                meta[rid] = (cm.group(1) if cm else None, bool(_LOG_CITE.search(ln)), bool(_FROM.search(ln)))
        m = _PLAN.match(ln) if section == "plans" else None
        if m:
            plans[m.group(1)] = [x.strip() for x in m.group(2).split(",") if x.strip()]
    return live, withdrawn, plans, meta


def _has_req_text(body):
    """Return True when body has alphanumeric text beyond log citations and punctuation."""
    return bool(re.search(r"[^\W_]", _LOG_CITE.sub("", body)))


def _parse_epic_req_ids(text):
    """Return live requirement IDs defined under ## Requirements in a linked prd-epic file."""
    ids = set()
    for section, ln in _iter_section_lines(text):
        if section != "requirements":
            continue
        m = _EPIC_BULLET_REQ.match(ln)
        if m:
            body = m.group(2)
            if not _WITHDRAWN.match(body) and _has_req_text(body):
                ids.add(m.group(1))
            continue
        tm = _EPIC_TABLE_REQ.match(ln)
        if tm:
            cells = [c.strip() for c in tm.group(2).split("|")]
            first_nonempty = next((c for c in cells if c), "")
            if not _WITHDRAWN.match(first_nonempty) and _has_req_text(tm.group(2)):
                ids.add(tm.group(1))
    return ids


def _load_epic_ids(epic_path, cache):
    if epic_path not in cache:
        if not epic_path.is_file():
            cache[epic_path] = ("missing", None)
        else:
            try:
                cache[epic_path] = ("ok", _parse_epic_req_ids(epic_path.read_text()))
            except (OSError, UnicodeDecodeError) as e:
                cache[epic_path] = ("error", type(e).__name__)
    return cache[epic_path]


def _epic_warnings(spec_path, item_id, req_id, req_meta, cache):
    canonical_rel, has_log, is_imported = req_meta
    if canonical_rel is None:
        if _EPIC_ID.match(req_id) and not (is_imported and req_id.startswith("FR-")):
            return [f"item {item_id} covers {req_id}, which has no canonical epic link in {spec_path.name}"]
        return []
    out = []
    if not has_log:
        out.append(f"item {item_id} covers {req_id}, whose SPEC.md entry is missing a [L<n>] log citation")
    epic_path = Path(canonical_rel) if Path(canonical_rel).is_absolute() else spec_path.parent / canonical_rel
    if epic_path.resolve() == spec_path.resolve():
        out.append(
            f"item {item_id} covers {req_id}, whose canonical epic link {canonical_rel!r} "
            f"points to {spec_path.name} itself instead of a distinct epic file"
        )
        return out
    status, payload = _load_epic_ids(epic_path, cache)
    if status == "missing":
        out.append(f"item {item_id} covers {req_id}, whose canonical epic file {canonical_rel!r} does not exist")
    elif status == "error":
        out.append(f"item {item_id} covers {req_id}, whose canonical epic file {canonical_rel!r} could not be read ({payload})")
    elif req_id not in payload:
        out.append(f"item {item_id} covers {req_id}, which linked epic {canonical_rel!r} does not define")
    return out


def warnings(spec):
    """Coverage warnings (list of str). Empty without a spec_ref."""
    ref = spec.get("spec_ref")
    if not ref:
        return []
    p = _resolve(ref["path"])
    if not p.is_file():
        return [f"spec_ref.path {ref['path']!r} does not exist; coverage not checked"]
    try:
        live, withdrawn, plans, meta = _parse(p.read_text())
    except (OSError, UnicodeDecodeError) as e:  # gone or unreadable after the check above: a warning, never an abort
        return [f"spec_ref.path {ref['path']!r} could not be read ({type(e).__name__}); coverage not checked"]
    out, epic_cache = [], {}
    if ref["plan"] not in plans:
        out.append(f"spec_ref.plan {ref['plan']!r} is not listed in {ref['path']}; "
                   f"it lists {sorted(plans)}")
    covered = set()
    for it in spec.get("items") or []:
        for i in it.get("covers") or []:
            covered.add(i)
            if i in withdrawn:
                out.append(f"item {it['id']} covers {i}, which {ref['path']} marks WITHDRAWN")
            elif i not in live:
                out.append(f"item {it['id']} covers {i}, which {ref['path']} does not define")
            else:
                out.extend(_epic_warnings(p, it["id"], i, meta[i], epic_cache))
    for i in plans.get(ref["plan"], []):
        if i not in covered:
            out.append(f"{ref['plan']} covers {i} in {ref['path']}, but no item covers {i}")
    return out
