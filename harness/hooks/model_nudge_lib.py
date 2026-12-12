#!/usr/bin/env python3
"""Shared parts of the model nudge (ADR 0007): the advice table, the state file, the turn ledger.

Standard library only: the hook's python3 has no yaml module. Every reader here answers
None (or {}) instead of raising, so a broken file silences the hook and never blocks a prompt.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
TABLE_PATH = HERE / "model_nudge_table.json"
NUDGE_DIR = Path(os.environ.get("MODEL_NUDGE_DIR", str(Path.home() / ".gearbox-state" / "routing" / "nudge")))
MODE_FILE = NUDGE_DIR / "mode"
STATE_DIR = NUDGE_DIR / "state"
LEDGER = Path(os.environ.get("MODEL_NUDGE_LEDGER", str(Path.home() / ".gearbox-state" / "routing" / "main-turns.ndjson")))
LEDGER_MAX_BYTES = 5_000_000  # shortcut: one size cap, no rotation; upgrade when a retro reads past it

TASK_TYPES = ("planning", "research", "engineering", "browser", "scoped_code",
              "document", "quick", "orchestrator", "machine", "unknown")
ADVICE_TYPES = TASK_TYPES[:7]            # types whose row names a model
ADVICE_MODELS = ("haiku", "sonnet", "opus", "fable")
MODES = ("on", "silent", "off")
MODEL_SOURCES = ("transcript", "switch", "statusline")
EFFORT_SOURCES = ("stop", "switch", "statusline", "settings")
NUDGE_KINDS = ("up", "down", "effort", "stuck")
EFFORTS = ("low", "medium", "high", "xhigh", "max")
# switch_source and entrypoint are open strings (ADR 0007): an unlisted value is counted, never malformed.
OWNER_SWITCH_SOURCES = ("command", "picker")
INTERACTIVE_ENTRYPOINT = "cli"
# The one list of turn-record fields: (name, type, required). The writer and the retro reader both import it.
TURN_FIELDS = (
    ("ts", "str", True), ("session", "str", True), ("turn", "int", True), ("task_type", "str", True),
    ("model", "str", False), ("model_source", "str", False), ("model_stale", "bool", False),
    ("effort", "str", False), ("effort_source", "str", False), ("context_tokens", "int", False),
    ("pushback_count", "int", True), ("model_changed_from", "str", False), ("switch_source", "str", False),
    ("prompt_start", "str", False), ("entrypoint", "str", True), ("advised", "dict", False),
    ("requested", "list", False), ("nudge_shown", "bool", True), ("nudge_kind", "str", False),
    ("would_nudge", "bool", True), ("followed_prev_nudge", "bool", False), ("decision_model", "str", False),
    ("stuck_off", "bool", False),
)
TURN_FIELD_NAMES = tuple(f[0] for f in TURN_FIELDS)
# I5, in one place: prompt text may live only in these fields, and only in the turn ledger.
PROMPT_FIELDS = ("prompt_start",)
PROMPT_MAX_CHARS = 80
# Fields that exist only on a real model change (see model_changed): the prompt fields and the switch facts.
CHANGE_FIELDS = ("model_changed_from", "switch_source") + PROMPT_FIELDS
# Every other string field has a closed shape, so no field outside PROMPT_FIELDS can carry free prompt text.
# Checked with fullmatch: `$` alone would accept a trailing newline.
SESSION_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")   # also a safe file name: no dot, no slash
MODEL_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@\[\]-]{0,79}")  # claude-opus-5-5, claude-opus-5-5[1m]
TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,31}")      # open-string values: switch_source, entrypoint
TS_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
_SHAPES = {"ts": TS_RE, "session": SESSION_RE, "model": MODEL_ID_RE, "model_changed_from": MODEL_ID_RE,
           "decision_model": MODEL_ID_RE, "switch_source": TOKEN_RE, "entrypoint": TOKEN_RE}


def now_utc():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean_ladder(values, name, expected, bad):
    if not values or not all(isinstance(v, str) for v in values):
        bad.append("%s is empty or holds a non-string" % name)
        return []
    if list(values) != list(expected):  # a ladder is a ranking: complete, once each, in the documented order
        bad.append("%s must be exactly %s" % (name, list(expected)))
    return values


def _check_prefix(prefix, bad):
    if not all(isinstance(v, str) and v for v in prefix.values()):
        bad.append("model_prefix holds a non-string prefix")
        return
    # alias_of takes the first match, so two aliases may never share or nest a prefix
    vals = list(prefix.values())
    if any(i != j and b.startswith(a) for i, a in enumerate(vals) for j, b in enumerate(vals)):
        bad.append("model_prefix has a duplicate or overlapping prefix")


def _row_accept(t, row, bad):
    if not isinstance(row["accept"], list) or not all(isinstance(a, str) for a in row["accept"]):
        bad.append("row %s accept is not a list of model aliases" % t)
        return []
    return row["accept"]


def _effort_reversed(row):
    return row["effort_start"] in EFFORTS and row["effort_top"] in EFFORTS and \
        EFFORTS.index(row["effort_start"]) > EFFORTS.index(row["effort_top"])


def _check_row(t, row, models, names, bad):
    if row is None:
        if t in ADVICE_TYPES:
            bad.append("row %s has no advice but the type needs one" % t)
        return
    if t not in ADVICE_TYPES:
        bad.append("row %s must be null: this type gets no advice" % t)
        return
    if not isinstance(row, dict) or not {"model", "effort_start", "effort_top", "accept"} <= set(row):
        bad.append("row %s is malformed" % t)
        return
    row_accept = _row_accept(t, row, bad)
    if not all(isinstance(row[k], str) for k in ("model", "effort_start", "effort_top")):
        bad.append("row %s model or effort is not a string" % t)
        return
    models.add(row["model"])
    models.update(row_accept)
    names.update((row["effort_start"], row["effort_top"]))
    if _effort_reversed(row):
        bad.append("row %s effort range is reversed" % t)


def _check_names(models, names, prefix, price_keys, bad):
    for m in sorted(models, key=str):
        if m not in prefix:
            bad.append("model %r has no id prefix" % (m,))
        if price_keys is not None and m not in price_keys:
            bad.append("model %r is not in the routing file's prices block" % (m,))
    for e in sorted(names, key=str):
        if e not in EFFORTS:
            bad.append("effort %r is not one of %s" % (e, EFFORTS))


def validate_table(table, price_keys=None):
    """List of problems in a table; empty means usable. With price_keys, every model must be one of them (I7)."""
    if not isinstance(table, dict):
        return ["table is not an object"]
    bad = []
    prefix = table.get("model_prefix")
    ladder = table.get("model_ladder")
    efforts = table.get("effort_ladder")
    types = table.get("types")
    if not isinstance(prefix, dict) or not isinstance(ladder, list) or not isinstance(efforts, list) or not isinstance(types, dict):
        return ["table lacks model_prefix, model_ladder, effort_ladder or types"]
    if not isinstance(table.get("version"), int) or isinstance(table.get("version"), bool):
        bad.append("version is missing or not an int")
    if not isinstance(table.get("source"), str) or not table["source"].strip():
        bad.append("source is missing or empty")
    ladder = _clean_ladder(ladder, "model_ladder", ADVICE_MODELS, bad)
    efforts = _clean_ladder(efforts, "effort_ladder", EFFORTS, bad)
    _check_prefix(prefix, bad)
    models = set(ladder) | set(prefix)
    names = set(efforts)
    if set(types) != set(TASK_TYPES):
        bad.append("types differ from %s" % (TASK_TYPES,))
    for t, row in types.items():
        _check_row(t, row, models, names, bad)
    _check_names(models, names, prefix, price_keys, bad)
    return bad


def _unique_keys(pairs):
    """json object hook: a repeated key raises, because plain json keeps the last one without a word."""
    keys = [k for k, _ in pairs]
    if len(keys) != len(set(keys)):
        raise ValueError("duplicate key in %s" % sorted({k for k in keys if keys.count(k) > 1}))
    return dict(pairs)


def read_table_json(path):
    """Parse a table file, refusing repeated keys. Raises OSError or ValueError."""
    return json.loads(Path(path).read_text(), object_pairs_hook=_unique_keys)


def load_table(path=None):
    """The table, or None when it is missing, unreadable or malformed (the hook then stays silent)."""
    try:
        table = read_table_json(path or TABLE_PATH)
    except (OSError, ValueError):
        return None
    return table if not validate_table(table) else None


def alias_of(table, model_id):
    """Alias (`opus`) for a full id (`claude-opus-5-5`), or None when it is not a known family."""
    if not table or not isinstance(model_id, str):
        return None
    for alias, prefix in table["model_prefix"].items():
        if model_id.startswith(prefix):
            return alias
    return None


def read_mode():
    """on, silent or off. A missing or odd mode file means on; nothing else is allowed to guess."""
    try:
        word = MODE_FILE.read_text(encoding="utf-8-sig").strip().lower()
    except (OSError, ValueError):
        return "on"
    return word if word in MODES else "on"


def state_path(session, suffix=".json"):
    """The session's file in STATE_DIR, or None when the id could reach outside it.

    Every read, write and delete of a state file goes through here. Two checks, because a character
    rule alone does not stop traversal: an allowlisted id, then the resolved path must sit in STATE_DIR
    (this also refuses a state file that is a symlink to somewhere else).
    """
    if not isinstance(session, str) or not SESSION_RE.fullmatch(session):
        return None
    path = STATE_DIR / (session + suffix)
    try:
        return path if path.resolve().parent == STATE_DIR.resolve() else None
    except (OSError, RuntimeError):
        return None


def read_state(session):
    """The session's state dict, or {} when absent, unreadable or the id is not safe."""
    path = state_path(session)
    if path is None:
        return {}
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}


def write_state(session, state):
    """Replace the state file atomically. False on any failure (unsafe id, prompt text, I/O); never raises.

    The state file never holds prompt text (I5): that lives only in the turn ledger, on a model change.
    """
    if not isinstance(state, dict) or any(f in state for f in PROMPT_FIELDS):
        return False
    path, tmp = state_path(session), state_path(session, ".json.tmp%d" % os.getpid())
    if path is None or tmp is None:
        return False
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(state, sort_keys=True))
        os.replace(tmp, path)
        return True
    except (OSError, TypeError, ValueError):
        try:
            tmp.unlink()  # never leave a half-written temp file behind
        except OSError:
            pass
        return False


_ENUMS = {"task_type": TASK_TYPES, "model_source": MODEL_SOURCES, "effort": EFFORTS,
          "effort_source": EFFORT_SOURCES, "nudge_kind": NUDGE_KINDS}
_PY = {"str": str, "int": int, "bool": bool, "dict": dict, "list": list}


def model_changed(record):
    """True only for a real model change this turn: both full ids known and different. The one I5 rule."""
    old, new = record.get("model_changed_from"), record.get("model")
    return isinstance(old, str) and isinstance(new, str) and old.lower() != new.lower()


def _nudge_problems(record):
    """A nudge needs a due nudge, a kind only when due, and never for a type that gets no advice."""
    bad = []
    due = record.get("would_nudge")
    if record.get("nudge_shown") and not due:
        bad.append("nudge_shown is true but would_nudge is false")
    if "nudge_kind" in record and not due:
        bad.append("nudge_kind is set but would_nudge is false")
    if due and record.get("task_type") not in ADVICE_TYPES:
        bad.append("would_nudge is true for a type that gets no advice (I6)")
    return bad


def turn_problems(record):
    """Why a record may not enter the ledger (contract in ADR 0007); empty means it may."""
    if not isinstance(record, dict):
        return ["not an object"]
    bad = []
    for name, kind, required in TURN_FIELDS:
        if name not in record:
            if required:
                bad.append("%s is required" % name)
            continue
        v = record[name]
        if not isinstance(v, _PY[kind]) or (kind == "int" and isinstance(v, bool)):
            bad.append("%s is not %s" % (name, kind))
        elif name in _ENUMS and v not in _ENUMS[name]:
            bad.append("%s has an unlisted value" % name)
        elif kind == "int" and v < (1 if name == "turn" else 0):
            bad.append("%s is out of range" % name)
        elif name in _SHAPES and not _SHAPES[name].fullmatch(v):
            bad.append("%s is not a %s-shaped value" % (name, name))
    if not model_changed(record):
        bad.extend("%s is allowed only on a real model change (I5)" % f for f in CHANGE_FIELDS if f in record)
    bad.extend("%s is longer than %d characters (I5)" % (f, PROMPT_MAX_CHARS) for f in PROMPT_FIELDS
               if isinstance(record.get(f), str) and len(record[f]) > PROMPT_MAX_CHARS)
    bad.extend(_nudge_problems(record))
    adv = record.get("advised")
    # ADR 0007: effort is left out when no effort was measured, so model-only (or effort-only) is valid
    if isinstance(adv, dict) and not (adv and set(adv) <= {"model", "effort"} and adv.get("model", "sonnet") in ADVICE_MODELS
                                      and adv.get("effort", "low") in EFFORTS):
        bad.append("advised is not {model: alias, effort: effort}")
    req = record.get("requested")
    if isinstance(req, list) and not (all(r in ("model", "effort") for r in req) and len(set(req)) == len(req)):
        bad.append("requested holds an unlisted value")
    return bad


def append_turn(record):
    """Append one turn record only if it meets the ADR 0007 contract; unknown fields are dropped. False on any failure."""
    try:
        row = {k: record[k] for k in TURN_FIELD_NAMES if k in record}
        if turn_problems(row):
            return False
        line = (json.dumps(row, sort_keys=True) + "\n").encode("utf-8")
        import shared_file  # lazy: a missing helper drops this one line, never the prompt
        # the cap holds after this append, under a sidecar lock
        return shared_file.append_capped(LEDGER, line, LEDGER_MAX_BYTES, rule="refuse") == "written"
    except Exception:  # noqa: BLE001 — a missing or raising helper drops this one line, never the prompt
        return False


# ---- recording a turn (session s02) ---------------------------------------------------------------
SETTINGS_PATH = Path(os.environ.get("MODEL_NUDGE_SETTINGS", str(Path.home() / ".claude" / "settings.json")))
TAIL_START, TAIL_MAX = 64 * 1024, 16 * 1024 * 1024  # transcript tail: doubles from 64 KB up to 16 MB


def obs(value, at=None):
    """One observation: what was seen and when the writer saw it (never a file time)."""
    return {"value": value, "observed_at": at or now_utc()}


def session_of(payload):
    """The payload's session id, else the hook environment's (probed: CLAUDE_CODE_SESSION_ID
    equals the payload's session_id in every event). None when neither is a safe id."""
    for sid in (payload.get("session_id"), os.environ.get("CLAUDE_CODE_SESSION_ID")):
        if isinstance(sid, str) and SESSION_RE.fullmatch(sid):
            return sid
    return None


def entrypoint_of(payload):
    """`cli` for an interactive session. Probed: the hook environment carries
    CLAUDE_CODE_ENTRYPOINT (`sdk-cli` under `claude -p`); the transcript's `entrypoint` is the fallback."""
    value = os.environ.get("CLAUDE_CODE_ENTRYPOINT")
    if not value:
        try:
            with open(payload.get("transcript_path"), "rb") as fh:
                for line in fh.read(TAIL_START).split(b"\n")[:60]:
                    value = value or (json.loads(line).get("entrypoint") if line.strip().startswith(b"{") else None)
        except (OSError, TypeError, ValueError, AttributeError):
            value = None
    return value if isinstance(value, str) and TOKEN_RE.fullmatch(value) else None


def is_recorded(payload):
    """I9: no agent_id, and an interactive entrypoint, unless MODEL_NUDGE_INCLUDE_HEADLESS=1 (e2e proofs only).
    Returns the entrypoint to record, or None when this payload records nothing."""
    if payload.get("agent_id"):
        return None
    entry = entrypoint_of(payload)
    if entry is None:
        return None  # cannot tell, so stay silent
    if entry != INTERACTIVE_ENTRYPOINT and os.environ.get("MODEL_NUDGE_INCLUDE_HEADLESS") != "1":
        return None
    return entry


def effort_level(value):
    """The rule of `effort_level` in hooks/dispatch-audit.py: the payload sends {"level": "high"}."""
    if isinstance(value, dict):
        value = value.get("level")
    return value if isinstance(value, str) and value in EFFORTS else None


def read_live(session):
    """The status line's last record for this session ({model, model_at, effort}, each validated), or {}.
    scripts/statusline.sh writes NUDGE_DIR/live/<session>.json; only a refreshed line names the live model."""
    if not isinstance(session, str) or not SESSION_RE.fullmatch(session):
        return {}
    try:
        raw = json.loads((NUDGE_DIR / "live" / (session + ".json")).read_text())
        m, e = raw["model"], raw.get("effort") or {}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}
    out = {}
    if isinstance(m, dict) and isinstance(m.get("value"), str) and MODEL_ID_RE.fullmatch(m["value"]):
        out["model"], out["model_at"] = m["value"], m.get("observed_at")
    if isinstance(e, dict) and e.get("value") in EFFORTS:
        out["effort"], out["effort_at"] = e["value"], e.get("observed_at")
    return out


def settings_value(key):
    try:
        v = json.loads(SETTINGS_PATH.read_text()).get(key)
    except (OSError, ValueError, AttributeError):
        return None
    return v if isinstance(v, str) else None


# Transcript "user" lines the session itself wrote around a built-in command (/model, /effort, ...): not a prompt.
NOT_A_PROMPT = re.compile(r"\s*<(?:local-command-|command-name>\s*/(?:model|effort|fast|clear|compact|exit|help|config|status|resume)\b)")


def _user_text(rec):
    """Prompt text of a real user line (typed, not a tool result, not a side chain), else None."""
    msg = rec.get("message") if isinstance(rec.get("message"), dict) else {}
    if rec.get("type") != "user" or rec.get("isSidechain") or rec.get("isMeta") or msg.get("role") != "user":
        return None
    c = msg.get("content")
    if isinstance(c, list):
        if any(isinstance(b, dict) and b.get("type") == "tool_result" for b in c):
            return None  # a tool's answer, even with a text block beside it, is never the owner's prompt
        parts = [b.get("text", "") for b in c if isinstance(b, dict) and b.get("type") == "text"]
        c = "\n".join(p for p in parts if isinstance(p, str)) if parts else None
    return c if isinstance(c, str) and not NOT_A_PROMPT.match(c) else None


def _tail_records(path, window):
    with open(path, "rb") as fh:
        size = fh.seek(0, 2)
        start = max(0, size - window)
        fh.seek(start)
        raw = fh.read()
    lines = raw.split(b"\n")
    lines = lines[1:] if start else lines  # the first line of a tail is partial
    recs = []
    for line in lines:
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if isinstance(r, dict):
            recs.append(r)
    return recs, start == 0


def last_turn(path):
    """What the transcript says about the newest turn: {"prompt", "prompt_id", "prompt_at", "model", "reply_text"}, or {}.

    `model` is the last main-chain reply AFTER the last user prompt, or None when no reply follows it yet
    (a Stop hook can fire before the record it reads). A reply of an earlier turn is never taken."""
    window = TAIL_START
    while True:
        try:
            recs, whole = _tail_records(path, window)
        except (OSError, TypeError):
            return {}
        idx = [i for i, r in enumerate(recs) if _user_text(r) is not None]
        if idx or whole or window >= TAIL_MAX:
            break
        window *= 2
    if not idx:
        return {}
    replies = [r.get("message") or {} for r in recs[idx[-1] + 1:] if r.get("type") == "assistant" and not r.get("isSidechain")]
    replies = [m for m in replies if isinstance(m.get("model"), str) and m["model"] != "<synthetic>"]
    texts = [b.get("text") for m in replies if isinstance(m.get("content"), list) for b in m["content"]
             if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str) and b["text"].strip()]
    last = recs[idx[-1]]  # identity facts of the newest prompt record: its uuid and its own timestamp (never a file time)
    return {"prompt": _user_text(last), "prompt_id": last.get("uuid"), "prompt_at": last.get("timestamp"), "model": replies[-1]["model"] if replies else None,
            "reply_text": texts[-1] if texts else None}


def prompt_text_of(path, uuid):
    """Text of the real user prompt whose transcript uuid is `uuid`, or None when it is not in the last 16 MB."""
    window = TAIL_START
    while True:
        try:
            recs, whole = _tail_records(path, window)
        except (OSError, TypeError):
            return None
        hit = next((r for r in recs if r.get("uuid") == uuid), None)
        if hit is not None or whole or window >= TAIL_MAX:
            return _user_text(hit) if hit is not None else None
        window *= 2
