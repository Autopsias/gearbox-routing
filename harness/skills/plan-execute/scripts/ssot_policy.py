#!/usr/bin/env python3
"""Parsers for the routing SSOT's executor_policy block.

A leaf module: egress.py and run.py both read these, and routing them through
either would make the import graph a cycle. Every parser FAILS CLOSED — an
absent, empty or unparseable block grants nothing.
"""
import os
import re
import time


def _ssot_block(ssot_text, key):
    """Comment-stripped body of the YAML block under the first non-commented
    `key:` line (the following lines indented deeper than the key line). The
    regex matchers below run ONLY inside their owning block, so commented-out
    or unrelated-block text can never manufacture policy (adversarial-review
    2026-07-10, Codex HIGH: a commented-out egress opt-in previously matched)."""
    lines = (ssot_text or "").splitlines()
    out, key_indent = [], None
    for ln in lines:
        stripped = ln.strip()
        if key_indent is None:
            m = re.match(rf"^(\s*){re.escape(key)}:", ln)
            if m and not stripped.startswith("#"):
                key_indent = len(m.group(1))
            continue
        if stripped and not stripped.startswith("#"):
            if len(ln) - len(ln.lstrip()) <= key_indent:
                break
            out.append(ln)
    return "\n".join(out)


# Inline-mapping entries ONLY ({ <path_key>: ..., expiry: ... } on one line) —
# block-style entries deliberately DON'T parse (fails closed; the SSOT documents
# the required shape beside each block). `(?<!\w)` keeps the `path:` matcher off
# `repo_path:`, so the two blocks can never read each other's entries.
def _inline_entry_re(path_key):
    return re.compile(
        rf"-\s*\{{[^}}]*(?<!\w){path_key}:\s*\"?([^\",}}]+)\"?[^}}]*"
        rf"expiry:\s*\"?(\d{{4}}-\d{{2}}-\d{{2}})\"?[^}}]*\}}"
    )


_OPT_IN_RE = _inline_entry_re("repo_path")
_ALLOWLIST_RE = _inline_entry_re("path")


def _content_allowlist(ssot_text):
    """Realpath'd, lowercased set of FILES with an UNEXPIRED entry in
    data_sensitivity_guard.content_scan_allowlist — a reviewed finding that no
    longer has to force a whole-repo egress opt-in.

    Same shape and the same fail-closed parsing as egress_opt_ins: inline
    mappings only, parsed from inside that block with comments stripped, so a
    block-style, commented-out or out-of-block entry never allows anything. It
    only ever silences a CONTENT finding — a `.env*` file is not allowlistable."""
    today = time.strftime("%Y-%m-%d")
    return {
        os.path.realpath(os.path.expanduser(m.group(1).strip())).lower()
        for m in _ALLOWLIST_RE.finditer(_ssot_block(ssot_text, "content_scan_allowlist"))
        if m.group(2) >= today
    }


def _opt_in_for(ssot_text, root, block_key):
    block = _ssot_block(ssot_text, block_key)
    if not block:
        return False
    real_root = os.path.realpath(str(root)).lower()
    today = time.strftime("%Y-%m-%d")
    for m in _OPT_IN_RE.finditer(block):
        repo_path, expiry = m.group(1).strip(), m.group(2)
        if os.path.realpath(os.path.expanduser(repo_path)).lower() == real_root and expiry >= today:
            return True
    return False


def _egress_opt_in(ssot_text, root):
    """True iff data_sensitivity_guard.egress_opt_ins (that block ONLY, comments
    stripped) carries an UNEXPIRED entry whose repo_path realpath-matches `root`
    (case-insensitive). No env-var bypass exists by design — the SSOT entry is
    the only key."""
    return _opt_in_for(ssot_text, root, "egress_opt_ins")


def _google_egress_opt_in(ssot_text, root):
    """True iff data_sensitivity_guard.google_egress_opt_ins carries an UNEXPIRED
    entry for `root`. Separate from Codex `egress_opt_ins` by design."""
    return _opt_in_for(ssot_text, root, "google_egress_opt_ins")


# Client approvals (owner decision): one line per client, no end date.
# `zai` is left out on purpose: a client approval never covers it.
_CLIENT_VENDORS = frozenset({"anthropic", "openai", "google"})
_CLIENT_KEYS = {"client", "names", "vendors", "approved_by", "date"}
# Marks that say "do not send" whoever the client is. No client approval clears them.
GENERIC_MARKS = frozenset({"client-confidential", "strictly-confidential", "do-not-distribute"})
_CLIENT_ENTRY_RE = re.compile(r"\s*-\s*\{([^{}]*)\}\s*(?:\s#.*)?")
_CLIENT_FIELD_RE = re.compile(r"\s*(\w+)\s*:\s*(?:\"([^\"]*)\"|([^\s\"]+))\s*")


def _client_entry(line):
    """Fields of one well-formed approval line, else None. Unknown, missing or
    repeated keys (an `expiry` too: this list has no end dates) void the line."""
    entry = _CLIENT_ENTRY_RE.fullmatch(line)
    parts = entry.group(1).split(",") if entry else []
    fields = [m for m in map(_CLIENT_FIELD_RE.fullmatch, parts) if m]
    if not len(fields) == len(parts) == len(_CLIENT_KEYS):
        return None
    out = {m.group(1): (m.group(2) or m.group(3) or "").strip() for m in fields}
    if set(out) != _CLIENT_KEYS or not all(out.values()):
        return None
    try:
        time.strptime(out["date"], "%Y-%m-%d")
    except ValueError:
        return None
    return None if GENERIC_MARKS & set(out["names"].lower().split()) else out


def client_approved_names(ssot_text, vendor):
    """Lowercased names of the clients whose text may go to `vendor`, from
    codex_peer.data_sensitivity_guard.client_model_approvals only. It clears a
    client NAME and nothing else: never a `.env*` file, a gitleaks finding, a
    missing scanner or a generic mark. Anything unreadable approves nothing."""
    if vendor not in _CLIENT_VENDORS:
        return frozenset()
    block = ssot_text
    for key in ("codex_peer", "data_sensitivity_guard", "client_model_approvals"):
        block = _ssot_block(block, key)
    entries = filter(None, map(_client_entry, block.splitlines()))
    return frozenset(name for e in entries if vendor in e["vendors"].lower().split()
                     for name in e["names"].lower().split())


def client_blocked_terms(ssot_text, deny_terms, vendors):
    """`deny_terms` that still stop a transfer to `vendors`. A term drops out only
    when EVERY vendor is approved for it. Callers search with what is left, so an
    approved name cannot hide a second, unapproved one."""
    cleared = [client_approved_names(ssot_text, v) for v in vendors]
    return tuple(t for t in deny_terms
                 if not cleared or not all(t.strip().lower() in names for names in cleared))


def client_path_approved(ssot_text, root, vendor):
    """True iff the real path of `root` holds, as a whole word, a name of a client approved for `vendor`."""
    real_root = os.path.realpath(str(root)).lower()
    return any(re.search(rf"(?<![a-z0-9]){re.escape(name)}(?![a-z0-9])", real_root)
               for name in client_approved_names(ssot_text, vendor))


# These choose no model company. Every other CLAUDE_CODE_USE_* switch counts as one (Bedrock, Vertex, Mantle, a gateway).
_NO_PROVIDER_SWITCHES = ("CLAUDE_CODE_USE_POWERSHELL_TOOL", "CLAUDE_CODE_USE_COWORK_PLUGINS", "CLAUDE_CODE_USE_CCR_V2")


def env_goes_to_anthropic(env):
    """False when these environment values send Claude Code to a company other than Anthropic."""
    return str(env.get("ANTHROPIC_BASE_URL", "")).strip().rstrip("/") in ("", "https://api.anthropic.com") and not any(
        key.startswith("CLAUDE_CODE_USE_") and key not in _NO_PROVIDER_SWITCHES
        and str(value).strip().lower() not in ("", "0", "false", "no", "off") for key, value in env.items())


def settings_go_to_anthropic(settings):
    """False when these Claude Code settings (parsed settings.json) name a gateway or another company, or are no object."""
    return (isinstance(settings, dict) and isinstance(settings.get("env", {}), dict)
            and not settings.get("apiKeyHelper") and not settings.get("forceLoginGatewayUrl")
            and settings.get("forceLoginMethod") != "gateway" and env_goes_to_anthropic(settings.get("env", {})))


_EXECUTOR_FOR_RE = re.compile(r"^\s*executor_for:\s*\[([^\]]*)\]", re.M)


def _executor_for(ssot_text):
    """Set of task_class names opted into dial-driven Codex execution — parsed
    ONLY from inside the `executor_policy:` block (comments stripped). Absent
    block / empty or unparseable list = opted into NOTHING (fail closed)."""
    m = _EXECUTOR_FOR_RE.search(_ssot_block(ssot_text, "executor_policy"))
    if not m:
        return frozenset()
    return frozenset(t.strip().lower() for t in m.group(1).split(",") if t.strip())


# Executor policy, enforcement half: which sessions are barred from
# unsupervised Codex execution, and the exception that refusing one raises.
# Lives here rather than in run.py so codex_command.py can enforce the bar
# without importing the orchestrator back.
def _session_barred(session):
    """Reason string when this session is barred from unsupervised Codex
    execution (linchpin class or irreversible work), else None.
    security_sensitive is deliberately NOT barred (SSOT executor_policy)."""
    if (session.get("task_class") or "").strip().lower() == "linchpin":
        return "task_class is linchpin"
    if "irreversible_change" in (session.get("peer_triggers") or []):
        return "peer_triggers declares irreversible_change"
    if (session.get("dispatch") or {}).get("guards_irreversible"):
        return "dispatch.guards_irreversible is set"
    return None


class UnroutableCodexSession(Exception):
    """A session declared/required to run on Codex whose Codex dispatch cannot be
    constructed. HARD-FAIL INVARIANT (s04 edge-case #2): this must surface as a
    loud BLOCKED, never fall through to the silent None→inherit-Claude path —
    a mis-routed Codex session quietly executing on Claude is the exact opposite
    of the feature."""


def is_canary(session):
    """True when the session carries the `routing_experiment: {kind: canary}` tag."""
    rx = session.get("routing_experiment")
    return isinstance(rx, dict) and rx.get("kind") == "canary"


def record_only_price_row(model, ssot_text):
    """True when the SSOT `prices:` block lists `model` with a RECORD ONLY note."""
    row = rf'^\s*"?{re.escape(model)}"?\s*:\s*\{{[^\n]*note:\s*"RECORD ONLY'
    return bool(model) and bool(re.search(row, ssot_text, re.M | re.I))


def canary_pin_cell(raw_model, reasoning_tier, ssot_text, canary):
    """`(model, effort)` for a canary-tagged session pinning a RECORD ONLY model, else None.
    Effort is the session's reasoning (never `ultra`; the tiers stop at max)."""
    raw = raw_model.strip() if isinstance(raw_model, str) else ""
    return (raw, reasoning_tier or "medium") if canary and record_only_price_row(raw, ssot_text) else None


def review_routes(text):
    """Parse the ordered inline lists used by both begin and the review gate."""
    verification = _ssot_block(_ssot_block(text, "executor_policy"), "verification")
    block = _ssot_block(verification, "review_routes")
    routes = {}
    for line in block.splitlines():
        row = re.fullmatch(r"\s*(\w+):\s*\[([\w, ]+)\]\s*(?:#.*)?", line)
        if not row or row[1] in routes:
            raise ValueError("invalid or duplicate review_routes row")
        executor = row[1]
        allowed = {"anthropic", "google"} if executor == "openai" else {"openai"}
        choices = [item.strip() for item in row[2].split(",")]
        if not set(choices) <= allowed or len(set(choices)) != len(choices):
            raise ValueError(f"invalid reviewer list for {executor}")
        routes[executor] = choices
    if set(routes) != {"openai", "anthropic", "google", "zai"}:
        raise ValueError("review_routes requires one row per executor")
    return routes
