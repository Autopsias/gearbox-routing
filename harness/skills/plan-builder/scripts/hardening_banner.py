"""Top-of-page hardening readiness banner for PLAN.html.

Renders an unmistakable signal at the top of <main> telling the operator
whether a plan has already been hardened and is ready to execute, was edited
after hardening (stale), still has blocking plan-killers, or has not yet been
hardened.

Source of truth order:
  1. Top-level `hardening` object in `spec.json` (written by `/plan-harden`
     during §4.2b backport, or via `build_plan.py --stamp-hardening`). Includes
     `spec_sha256` so post-hardening edits to `spec.json` automatically flag
     the banner as stale.
  2. Fallback: sibling `PLAN-HARDEN-SUMMARY.md` (for older hardened plans
     rebuilt before `spec.json` carried a `hardening` block).

Kept out of `build_plan.py` to respect its file-size ratchet bound.
"""

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re

VALID_MODES = ("full", "quick", "codex")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

_RE_BLOCKERS = re.compile(r"^\s*blockers_remaining\s*:\s*(\d+)\s*(?:#.*)?$", re.MULTILINE)
_RE_RECOMMEND = re.compile(
    r"^\s*recommend_exit_now\s*:\s*(yes|no|true|false)\s*(?:#.*)?$", re.MULTILINE | re.IGNORECASE
)
_RE_APPLIED = re.compile(r"^\s*hardenings_applied\s*:\s*(\d+)\s*(?:#.*)?$", re.MULTILINE)
_RE_TIMESTAMP = re.compile(r"\btimestamp\s+([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.+-]+Z?)")
_RE_VERIFY = re.compile(r"\bverify=([A-Za-z0-9@._/-]+)")


def _esc(s):
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _attr(s):
    return _esc(s).replace('"', "&quot;")


_EXCLUDED_HASH_KEYS = frozenset({"hardening", "created", "research_env"})


def compute_spec_hash(spec):
    """Canonical SHA-256 of authored `spec` content, excluding builder/hardener stamps."""
    payload = {k: v for k, v in spec.items() if k not in _EXCLUDED_HASH_KEYS}
    raw = json.dumps(
        payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _validate_optional_fields(h):
    applied = h.get("hardenings_applied")
    if applied is not None and (isinstance(applied, bool) or not isinstance(applied, int) or applied < 0):
        raise ValueError("'hardening.hardenings_applied' must be a non-negative integer")
    mode = h.get("mode")
    if mode is not None and mode not in VALID_MODES:
        raise ValueError(f"'hardening.mode' must be one of {VALID_MODES!r}, got {mode!r}")
    verify = h.get("verify_outcome")
    if verify is not None and (not isinstance(verify, str) or not verify.strip()):
        raise ValueError("'hardening.verify_outcome' must be a non-empty string")
    sha = h.get("spec_sha256")
    if sha is not None and (not isinstance(sha, str) or not _SHA256_RE.match(sha)):
        raise ValueError("'hardening.spec_sha256' must be a 64-character lowercase hex SHA-256")


def validate_hardening(spec):
    """Validate optional top-level `hardening` metadata in `spec.json`."""
    h = spec.get("hardening")
    if h is None:
        return
    if not isinstance(h, dict):
        raise ValueError("'hardening' must be an object when provided")
    if not isinstance(h.get("timestamp"), str) or not h["timestamp"].strip():
        raise ValueError("'hardening.timestamp' must be a non-empty ISO-8601 string")

    blockers = h.get("blockers_remaining")
    if isinstance(blockers, bool) or not isinstance(blockers, int) or blockers < 0:
        raise ValueError("'hardening.blockers_remaining' must be a non-negative integer")
    rec = h.get("recommend_exit_now")
    if not isinstance(rec, bool):
        raise ValueError("'hardening.recommend_exit_now' must be a boolean")
    if blockers > 0 and rec:
        raise ValueError(
            "'hardening.recommend_exit_now' cannot be true when "
            f"'hardening.blockers_remaining' is {blockers}"
        )
    _validate_optional_fields(h)


def manifest_hardening(spec):
    """Return `{"hardening": ...}` dict for `gen_manifest` unpacking, or `{}`."""
    h = spec.get("hardening")
    return {"hardening": dict(h)} if isinstance(h, dict) and h else {}


def parse_summary_fallback(plan_dir):
    """Parse sibling `PLAN-HARDEN-SUMMARY.md` when `spec.json` has no `hardening`."""
    if plan_dir is None:
        return None
    summary_path = Path(plan_dir) / "PLAN-HARDEN-SUMMARY.md"
    if not summary_path.is_file():
        return None
    try:
        text = summary_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None

    m_blockers = _RE_BLOCKERS.search(text)
    m_recommend = _RE_RECOMMEND.search(text)
    if not m_blockers or not m_recommend:
        return None

    rec_val = m_recommend.group(1).lower() in ("yes", "true")
    record = {
        "blockers_remaining": int(m_blockers.group(1)),
        "recommend_exit_now": rec_val,
        "_source": "summary_file",
    }
    m_applied = _RE_APPLIED.search(text)
    if m_applied:
        record["hardenings_applied"] = int(m_applied.group(1))
    m_ts = _RE_TIMESTAMP.search(text)
    if m_ts:
        record["timestamp"] = m_ts.group(1)
    m_verify = _RE_VERIFY.search(text)
    if m_verify:
        record["verify_outcome"] = m_verify.group(1)
    return record


def _fmt_timestamp(ts):
    if not ts:
        return ""
    s = str(ts).strip()
    if "T" in s:
        date_part, rest = s.split("T", 1)
        time_part = rest[:5]
        suffix = " UTC" if s.endswith("Z") else ""
        return f"{date_part} {time_part}{suffix}"
    return s


def _build_meta_parts(h, source, summary_exists):
    parts = []
    ts_str = _fmt_timestamp(h.get("timestamp", ""))
    if ts_str:
        parts.append(f"Hardened {_esc(ts_str)}")
    if h.get("mode"):
        parts.append(f"mode: {_esc(h['mode'])}")
    if h.get("hardenings_applied") is not None:
        n = int(h["hardenings_applied"])
        parts.append(f"{n} {'hardening' if n == 1 else 'hardenings'}")
    if h.get("verify_outcome"):
        parts.append(f"verify: {_esc(h['verify_outcome'])}")
    if source == "summary_file":
        parts.append("read from <code>PLAN-HARDEN-SUMMARY.md</code>")
    elif summary_exists:
        parts.append("summary: <code>PLAN-HARDEN-SUMMARY.md</code>")
    return parts


def _review_passed(report):
    """Read the verdict, ignoring individual check rows."""
    if report.is_symlink() or not report.is_file():
        return False
    lines = report.read_text(encoding="utf-8").splitlines()
    verdicts = []
    first = True
    pending = False
    for line in lines:
        text = line.strip().lstrip("# ").replace("**", "").strip()
        if not text or text.lower() == "findings":
            continue
        if pending:
            verdicts.append(text)
            pending = False
        elif re.match(r"^verdict\s*:", text, re.I):
            value = text.partition(":")[2].strip()
            pending = not value
            if value:
                verdicts.append(value)
        elif first and re.match(r"^(PASS|REVISE|FAIL|BLOCKED)\b", text, re.I):
            verdicts.append(text)
        first = False
    return not pending and bool(verdicts) and all(
        re.match(r"^PASS(?:$|[.:]|\s+[-–—])", v, re.I) for v in verdicts
    )


def _review_conflict(h, plan_dir):
    """Match the stamped round, not file timestamps or superseded reviews."""
    outcome = h.get("verify_outcome") or ""
    if re.match(r"^(?:revise|fail(?:ed)?|blocked|pending)\b", outcome, re.I):
        return True
    if plan_dir is None:
        return False
    folder = Path(plan_dir) / "_codex"
    if folder.is_symlink():
        return True
    try:
        summary = Path(plan_dir) / "PLAN-HARDEN-SUMMARY.md"
        text = summary.read_text(encoding="utf-8") if summary.is_file() else ""
        names = set(re.findall(
            r"\[independent review\]\(_codex/(verify-[\w.-]+\.last-message\.txt)\)", text, re.I
        ))
        match = re.search(r"@r(\d+)\b", outcome, re.I)
        reports = list(folder.glob("verify-*.last-message.txt"))
        if match:
            prefix = f"verify-r{match[1]}."
            names.update(p.name for p in reports if p.name.startswith(prefix))
            names.update(re.findall(
                rf"log=_codex/(verify-r{match[1]}[.][\w.-]*last-message[.]txt)\b", text
            ))
        elif reports and not names:
            return True
        if not names:
            # Older plans without independent reports retain the existing stamp rules.
            return bool(reports)
        return not all(_review_passed(folder / name) for name in names)
    except (OSError, UnicodeError):
        return True


def resolve_hardening_state(spec, plan_dir=None):
    """Resolve banner state (`ready`, `stale`, `blocked`, `unhardened`) and copy."""
    summary_exists = (
        plan_dir is not None and (Path(plan_dir) / "PLAN-HARDEN-SUMMARY.md").is_file()
    )
    h = spec.get("hardening")
    source = "spec"
    if not isinstance(h, dict) or not h:
        h = parse_summary_fallback(plan_dir)
        source = "summary_file" if h else "none"

    if not h:
        return {
            "state": "unhardened",
            "badge": "Not yet hardened",
            "headline": "Pre-flight hardening has not run on this plan.",
            "meta_parts": [
                "Run <code>/plan-harden</code> before executing, or proceed only if you intend to skip hardening."
            ],
            "source": "none",
            "summary_exists": summary_exists,
        }

    blockers = int(h.get("blockers_remaining", 0))
    recommend = bool(h.get("recommend_exit_now", False))
    recorded_sha = h.get("spec_sha256")
    is_stale = bool(recorded_sha and recorded_sha != compute_spec_hash(spec))
    meta_parts = _build_meta_parts(h, source, summary_exists)

    disagreements = summary_disagreements(h, plan_dir) if source == "spec" else []
    if disagreements:
        # The summary was edited without a re-stamp: never show either record as the truth.
        return {
            "state": "stale", "badge": "Hardened · Records disagree",
            "headline": "The <code>spec.json</code> hardening stamp and <code>PLAN-HARDEN-SUMMARY.md</code> disagree ("
            + _esc("; ".join(disagreements))
            + ") — re-stamp with <code>build_plan.py --rebuild --stamp-hardening</code>.",
            "meta_parts": meta_parts, "source": source, "summary_exists": summary_exists,
        }

    if blockers > 0 or not recommend:
        noun = "plan-killer" if blockers == 1 else "plan-killers"
        headline = (
            f"{blockers} blocking {noun} remaining — resolve before running <code>/plan-execute</code>."
            if blockers > 0
            else "Hardening did not recommend execution — resolve open issues and re-run <code>/plan-harden</code>."
        )
        if is_stale:
            meta_parts.append("spec edited since last run")
        return {
            "state": "blocked", "badge": "Hardened · Blocked", "headline": headline,
            "meta_parts": meta_parts, "source": source, "summary_exists": summary_exists,
        }

    if source == "spec" and not recorded_sha:
        return {
            "state": "stale", "badge": "Review version unverified",
            "headline": "The review has no version hash. Run <code>/plan-harden</code> again before execution.",
            "meta_parts": meta_parts, "source": source, "summary_exists": summary_exists,
        }

    if is_stale:
        return {
            "state": "stale", "badge": "Hardened · Edited since hardening",
            "headline": "<code>spec.json</code> changed after the last hardening pass — re-run <code>/plan-harden</code> before executing.",
            "meta_parts": meta_parts, "source": source, "summary_exists": summary_exists,
        }

    if _review_conflict(h, plan_dir):
        return {
            "state": "blocked", "badge": "Hardened · Blocked",
            "headline": "The independent review does not confirm readiness. "
                        "Check the verdict and re-run <code>/plan-harden</code>.",
            "meta_parts": meta_parts, "source": source, "summary_exists": summary_exists,
        }

    return {
        "state": "ready", "badge": "Hardened · Ready to execute",
        "headline": "Pre-flight hardening passed with 0 blockers — ready for <code>/plan-execute</code>.",
        "meta_parts": meta_parts, "source": source, "summary_exists": summary_exists,
    }


def summary_disagreements(h, plan_dir):
    """List envelope fields where PLAN-HARDEN-SUMMARY.md differs from the spec stamp `h`."""
    env = parse_summary_fallback(plan_dir)
    if env is None:
        return []
    return [
        f"{k}: stamp {h.get(k)!r}, summary {env[k]!r}"
        for k in ("blockers_remaining", "recommend_exit_now")
        if h.get(k) != env[k]
    ]


def insert_summary_block(html, plan_dir):
    """Put PLAN-HARDEN-SUMMARY.md before the last </main>, so a rebuild never drops it."""
    path = Path(plan_dir) / "PLAN-HARDEN-SUMMARY.md" if plan_dir is not None else None
    if path is None or not path.is_file() or "</main>" not in html:
        return html
    text = path.read_text(encoding="utf-8", errors="replace")
    block = (
        "<!-- PLAN-HARDEN-SUMMARY:BEGIN -->\n"
        '<section id="plan-harden-summary" class="plan-harden-summary" '
        'style="max-width:960px;margin:2rem auto;padding:1rem;border:1px solid #888;border-radius:8px">'
        '<pre style="white-space:pre-wrap;font:13px/1.45 ui-monospace,monospace">'
        f"{_esc(text)}</pre></section>\n<!-- PLAN-HARDEN-SUMMARY:END -->\n"
    )
    head, sep, tail = html.rpartition("</main>")
    return head + block + sep + tail


def render_hardening_banner(spec, plan_dir=None):
    """Render the top-of-page hardening readiness banner HTML."""
    info = resolve_hardening_state(spec, plan_dir=plan_dir)
    state = info["state"]
    icon = {"ready": "✓", "stale": "⚠", "blocked": "✕", "unhardened": "○"}[state]
    meta_html = ""
    if info["meta_parts"]:
        meta_html = f'\n    <div class="hardening-meta">{" · ".join(info["meta_parts"])}</div>'
    return (
        f'<section class="hardening-banner" id="hardening-banner" '
        f'data-hardening-state="{_attr(state)}" '
        f'data-hardening-source="{_attr(info["source"])}" '
        f'aria-label="Plan hardening status">\n'
        f'  <span class="hardening-badge" aria-hidden="false">{icon} {_esc(info["badge"])}</span>\n'
        f'  <div class="hardening-body">\n'
        f'    <div class="hardening-headline">{info["headline"]}</div>{meta_html}\n'
        f'  </div>\n'
        f'</section>'
    )


def stamp_spec_hardening(spec_path, raw_json, normalized_spec):
    """Stamp `hardening` metadata + `spec_sha256` into `spec_path` and return the record."""
    try:
        payload = json.loads(raw_json)
    except json.JSONDecodeError as exc:
        raise ValueError(f"--stamp-hardening must be valid JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError("--stamp-hardening must be a JSON object")

    record = dict(payload)
    if not str(record.get("timestamp") or "").strip():
        record["timestamp"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    record["spec_sha256"] = compute_spec_hash(normalized_spec)

    # Validate before writing anything to disk.
    validate_hardening({"hardening": record})

    spec_path = Path(spec_path)
    disk_spec = json.loads(spec_path.read_text(encoding="utf-8"))
    disk_spec["hardening"] = record
    spec_path.write_text(
        json.dumps(disk_spec, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return record
