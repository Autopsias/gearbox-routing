#!/usr/bin/env python3
"""Read this session's live context size out of its own transcript tail.

The formula is byerlikaya/claude-starter-kit ``plugin/hooks/context-usage.sh``'s:
context = ``input_tokens`` + ``cache_read_input_tokens`` +
``cache_creation_input_tokens`` of the LAST assistant usage entry.  The
statusline's own ``context_window`` JSON is CUMULATIVE and wrong for this
purpose (anthropics/claude-code#13783).

WHOLE JSONL RECORDS, NEVER A BYTE WINDOW.  A single assistant record carrying
large tool output is routinely bigger than 64 KB, so the reader starts at a
64 KB tail, always drops the (necessarily partial) first line, and DOUBLES the
window up to a bounded 4 MB until it finds a complete record.  A reader that
truncated instead would return ``None``, which under the veto's rule (e) means
the veto silently stops working.

WHAT ``ctx`` HAS TO MEAN: the size of the NEXT request, not the size of the
last one.  Summing the last assistant record's input + cache tokens alone
measures what was already sent and stops there — it excludes that turn's own
``output_tokens`` and every tool result appended after it.  the recorded run's measured
trigger series steps ~15.5 k per turn on turns whose ``output_tokens`` is 1, so
almost all of that growth is the trailing tool results.  Under-reading context
is the same direction of error as over-stating the window: both leave the veto
deferring past the point where the session actually dies.  So the reader adds
the output tokens (exact) and a byte estimate of the records that follow
(crude, and deliberately biased high).

``context_tokens`` ALWAYS returns a THREE-tuple.  Every error path returns
``(None, None, 'measurement_unavailable:<reason>')`` — a malformed line, a
missing file, a permission error, the bounded search finding nothing.  A caller
unpacking three values must never meet two.
"""

from __future__ import annotations

import json
import os

START_BYTES = 64 * 1024
MAX_BYTES = 4 * 1024 * 1024

# The usage fields that make up the context of the NEXT request.
# INPUT_FIELDS is what was sent for the last assistant turn; at least one must
# be present for a record to count as a usage record at all.
INPUT_FIELDS = (
    "input_tokens",
    "cache_read_input_tokens",
    "cache_creation_input_tokens",
)
# CARRIED_FORWARD_FIELDS is what that turn ADDED and the next request must also
# carry. Optional: a record without them still counts, it just measures less.
CARRIED_FORWARD_FIELDS = ("output_tokens",)

# ponytail: bytes/4 is the standard crude token estimate, applied to the records
# that follow the last assistant usage block (tool results, user turns) because
# nothing in the transcript counts them for us. It runs HIGH on JSON-escaped
# text, and high is the safe direction here: over-reading ctx releases the veto
# earlier. Upgrade path if it ever matters — a real tokenizer, or a usage block
# that reports the trailing content, whichever Claude Code offers first.
BYTES_PER_TOKEN = 4

# No built-in window table (measured across 9,933 transcripts): bare
# model ids span multiple windows (e.g. opus[1m] vs opus) and overstating a
# window kills a session. Window comes only from transcript contextWindow,
# OVERRIDE_FILE, or an explicit "[1m]" suffix; otherwise None (rule e = ALLOW).
LONG_CONTEXT_MARKER = "[1m]"
LONG_CONTEXT_WINDOW = 1_000_000
SYNTHETIC_MODEL = "<synthetic>"

# Operator calibration file: {"<model id prefix>": <tokens>}, absent by default.
OVERRIDE_FILE = "~/.gearbox-state/compaction/model-windows.json"


def _is_nonneg_int(value) -> bool:
    """Exact non-negative integer (rejects bool, float, negative, NaN/Inf)."""
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _is_pos_int(value) -> bool:
    """Exact positive integer (rejects bool, float, <=0, NaN/Inf)."""
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _first_int(*values):
    for value in values:
        if _is_pos_int(value):
            return value
    return None


def _overrides():
    try:
        with open(os.path.expanduser(OVERRIDE_FILE), encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return ()
    if not isinstance(data, dict):
        return ()
    return tuple((str(k), v) for k, v in data.items() if _is_pos_int(v))


def window_for_model_with_origin(model):
    """(context_window, origin) for a model id, where origin is 'override',
    'model_id', or None when it cannot be known.

    Order: the operator's override file, then the model id's own "[1m]"
    self-declaration.  There is no built-in table — see the block at the top of
    this file for why one cannot be made safe.
    """
    if not isinstance(model, str) or not model:
        return None, None
    best = None
    for prefix, window in _overrides():
        if model.startswith(prefix) and (best is None or len(prefix) > best[0]):
            best = (len(prefix), window)
    if best is not None:
        return best[1], "override"
    if LONG_CONTEXT_MARKER in model:
        return LONG_CONTEXT_WINDOW, "model_id"
    return None, None  # not a guess — rule (e) reads None as ALLOW


def window_for_model(model):
    """Context window for a model id, or None when it cannot be known."""
    return window_for_model_with_origin(model)[0]


def _parse_record(line):
    try:
        record = json.loads(line)
    except (ValueError, TypeError):
        return None
    return record if isinstance(record, dict) else None


def _is_compaction_boundary(record):
    return (
        record.get("subtype") == "compact_boundary"
        or record.get("isCompactSummary") is True
        or record.get("type") == "summary"
    )


def _classify_usage_dict(record, message, usage, completed, skip_synthetic=False):
    if any(name in usage and not _is_nonneg_int(usage[name]) for name in INPUT_FIELDS + CARRIED_FORWARD_FIELDS):
        return "invalid", "invalid_usage"
    sent = tuple(usage[name] for name in INPUT_FIELDS if name in usage)
    carried = tuple(usage[name] for name in CARRIED_FORWARD_FIELDS if name in usage)
    raw_windows = (usage.get("contextWindow"), message.get("contextWindow"), record.get("contextWindow"))
    if any(value is not None and not _is_pos_int(value) for value in raw_windows):
        return "invalid", "invalid_context_window"
    if not sent:
        return ("invalid", "invalid_usage") if (usage or completed) else ("skip", None)
    observed_input = sum(sent)
    ctx_with_output = observed_input + sum(carried)
    model = message.get("model") or record.get("model")
    if skip_synthetic and model == SYNTHETIC_MODEL and ctx_with_output == 0:
        return "skip", "synthetic"
    window = _first_int(*raw_windows)
    origin = "transcript" if window is not None else None
    if window is None:
        window, origin = window_for_model_with_origin(model)
    return "ok", (ctx_with_output, observed_input, window, origin)


def _classify_usage_line(line, skip_synthetic=False):
    """Return ('ok', detail), ('invalid', reason), or ('skip', None)."""
    record = _parse_record(line)
    if record is None:
        return "skip", None
    if _is_compaction_boundary(record):
        return "invalid", "post_compact_no_usage"
    message = record.get("message")
    if not isinstance(message, dict):
        return ("invalid", "invalid_usage") if record.get("type") == "assistant" else ("skip", None)
    if record.get("type") != "assistant" and message.get("role") != "assistant":
        return "skip", None
    completed = message.get("stop_reason") is not None or record.get("stop_reason") is not None
    if "usage" not in message:
        raw_top = (message.get("contextWindow"), record.get("contextWindow"))
        if any(v is not None and not _is_pos_int(v) for v in raw_top):
            return "invalid", "invalid_context_window"
        return ("invalid", "invalid_usage") if completed else ("skip", None)
    usage = message.get("usage")
    if not isinstance(usage, dict):
        return "invalid", "invalid_usage"
    return _classify_usage_dict(record, message, usage, completed, skip_synthetic=skip_synthetic)


def usage_from_line(line, carry_forward=True):
    """(ctx_tokens, model_window) for one COMPLETE assistant usage record.

    Returns None for anything else — a fragment, a non-JSON line, a user
    record, an assistant record with no usage block, or a zero-usage
    `<synthetic>` record.  Callers scan backwards and keep going until this
    returns a pair.

    ``carry_forward=False`` sums the INPUT fields only, dropping this turn's
    own output.  context_after_compaction() wants it: the input of the first
    request after a boundary IS the post-compaction context, and that turn's
    output is not part of it.
    """
    status, detail = _classify_usage_line(line, skip_synthetic=True)
    if status != "ok":
        return None
    ctx_with_output, observed_input, window, _origin = detail
    return (ctx_with_output if carry_forward else observed_input), window


def _scan_tail_full(raw, start):
    """((ctx_with_output, observed_input, model_window), trailing_bytes)."""
    lines = raw.split(b"\n")
    if start:
        lines = lines[1:]  # mid-file tail starts with a partial line
    trailing = 0
    for line in reversed(lines):
        if not line.strip():
            continue
        status, detail = _classify_usage_line(line, skip_synthetic=True)
        if status == "ok":
            return (detail[0], detail[1], detail[2]), trailing
        if status == "invalid" and detail == "post_compact_no_usage":
            return "post_compact_no_usage", 0
        if (status, detail) != ("skip", "synthetic"):
            trailing += len(line) + 1  # + the newline that separated it
    return None, 0


def _scan_tail(raw, start):
    """(last complete assistant usage record, bytes of the records AFTER it)."""
    found, trailing = _scan_tail_full(raw, start)
    if isinstance(found, tuple):
        return (found[0], found[2]), trailing
    return found, trailing


def _resolve(found, trailing_bytes):
    ctx, model_window = found
    ctx += trailing_bytes // BYTES_PER_TOKEN
    if model_window is not None and ctx > model_window:
        return (ctx, None, "read:model_window_contradicted")
    if model_window is None:
        return (ctx, None, "read:no_model_window")
    return (ctx, model_window, "read")


def _resolve_observed(found, trailing_bytes):
    ctx_base, observed_input, model_window = found
    ctx = ctx_base + trailing_bytes // BYTES_PER_TOKEN
    if model_window is not None and ctx > model_window:
        return (ctx, observed_input, None, "read:model_window_contradicted")
    if model_window is None:
        return (ctx, observed_input, None, "read:no_model_window")
    return (ctx, observed_input, model_window, "read")


def _scan_tail_detail(raw, start):
    lines = raw.split(b"\n")
    if start:
        lines = lines[1:]
    trailing = 0
    for line in reversed(lines):
        if not line.strip():
            continue
        status, detail = _classify_usage_line(line)
        if status == "ok":
            return "ok", detail, trailing
        if status == "invalid":
            return "invalid", detail, trailing
        trailing += len(line) + 1
    return "none", None, 0


def _resolve_detail(found, trailing_bytes):
    ctx_base, observed_input, model_window, window_origin = found
    ctx_estimated = ctx_base + trailing_bytes // BYTES_PER_TOKEN
    if model_window is not None and ctx_estimated > model_window:
        return (
            ctx_estimated, observed_input, None, window_origin,
            "read:model_window_contradicted",
        )
    if model_window is None:
        return (ctx_estimated, observed_input, None, None, "read:no_model_window")
    return (ctx_estimated, observed_input, model_window, window_origin, "read")


def context_tokens_detail(transcript_path):
    """(ctx_estimated, observed_input_ctx, model_window, window_origin, source).

    observed_input_ctx sums ONLY INPUT_FIELDS (no output_tokens, no trailing
    bytes). window_origin is 'transcript', 'model_id', 'override', or None.
    """
    if not transcript_path:
        return (None, None, None, None, "measurement_unavailable:no_transcript_path")
    try:
        size = os.path.getsize(transcript_path)
    except OSError as exc:
        return (None, None, None, None, "measurement_unavailable:" + type(exc).__name__)
    if size <= 0:
        return (None, None, None, None, "measurement_unavailable:empty_transcript")

    window = START_BYTES
    while True:
        start = max(0, size - window)
        try:
            with open(transcript_path, "rb") as handle:
                handle.seek(start)
                raw = handle.read(size - start)
        except OSError as exc:
            return (
                None, None, None, None, "measurement_unavailable:" + type(exc).__name__
            )
        status, found, trailing = _scan_tail_detail(raw, start)
        if status == "ok":
            return _resolve_detail(found, trailing)
        if status == "invalid":
            return (None, None, None, None, "measurement_unavailable:" + found)
        if start == 0 or window >= MAX_BYTES:
            return (None, None, None, None, "measurement_unavailable:no_usage_record")
        window *= 2


def _read_main_tail(transcript_path, scanner):
    if not transcript_path:
        return None, 0, "measurement_unavailable:no_transcript_path"
    try:
        size = os.path.getsize(transcript_path)
    except OSError as exc:
        return None, 0, "measurement_unavailable:" + type(exc).__name__
    if size <= 0:
        return None, 0, "measurement_unavailable:empty_transcript"
    window = START_BYTES
    while True:
        start = max(0, size - window)
        try:
            with open(transcript_path, "rb") as handle:
                handle.seek(start)
                raw = handle.read(size - start)
        except OSError as exc:
            return None, 0, "measurement_unavailable:" + type(exc).__name__
        found, trailing = scanner(raw, start)
        if isinstance(found, tuple):
            return found, trailing, None
        if found == "post_compact_no_usage":
            return None, 0, "measurement_unavailable:post_compact_no_usage"
        if start == 0 or window >= MAX_BYTES:
            return None, 0, "measurement_unavailable:no_usage_record"
        window *= 2


def context_tokens(transcript_path):
    """(tokens, model_window, source) — source is 'read' or a reason string."""
    found, trailing, err = _read_main_tail(transcript_path, _scan_tail)
    return (None, None, err) if err is not None else _resolve(found, trailing)


def context_tokens_observed(transcript_path):
    """(ctx_estimated, observed_input, model_window, source) in one snapshot read."""
    found, trailing, err = _read_main_tail(transcript_path, _scan_tail_full)
    return (None, None, None, err) if err is not None else _resolve_observed(found, trailing)


def compact_summary_chars(transcript_path):
    """Chars in the summary Claude Code injects right after a compaction, or
    None when the transcript carries no boundary at all.

    MEASURED against a real on-disk transcript at a live compaction boundary:
    the boundary itself is a record shaped
    ``{"type":"system","subtype":"compact_boundary","content":"Conversation
    compacted",...}`` — its own ``content`` is a fixed label, never the
    summary. The actual re-orientation text the next turn reads is the record
    that follows it, ``{"type":"user","message":{"role":"user","content":
    "<summary text>"}}`` with a plain-string content. This counts THAT
    string's length; the boundary record's own label is never measured.

    ponytail: reads the WHOLE file rather than a bounded tail. Compaction
    shrinks the CONTEXT, not the transcript file — even a very large
    transcript carrying a compact_boundary reads in tens of ms, so the whole-file read stays cheap enough;
    upgrade to a bounded tail scan like context_tokens() if that measured cost
    ever stops holding.
    """
    if not transcript_path:
        return None
    try:
        with open(transcript_path, "rb") as handle:
            raw = handle.read()
    except OSError:
        return None
    lines = [line for line in raw.split(b"\n") if line.strip()]
    boundary_at = None
    for index in range(len(lines) - 1, -1, -1):
        try:
            record = json.loads(lines[index])
        except (ValueError, TypeError):
            continue
        if isinstance(record, dict) and record.get("subtype") == "compact_boundary":
            boundary_at = index
            break
    if boundary_at is None:
        return None
    for line in lines[boundary_at + 1:]:
        try:
            record = json.loads(line)
        except (ValueError, TypeError):
            continue
        message = record.get("message") if isinstance(record, dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, str) and content:
            return len(content)
    return None


if __name__ == "__main__":  # pragma: no cover - hand probe
    import sys

    print(context_tokens(sys.argv[1] if len(sys.argv) > 1 else None))


# --- the post-compaction context, which PostCompact CANNOT measure ----------


def _last_boundary_index(lines):
    """Index of the last ``compact_boundary`` record in ``lines``, or None."""
    for index in range(len(lines) - 1, -1, -1):
        try:
            record = json.loads(lines[index])
        except (ValueError, TypeError):
            continue
        if isinstance(record, dict) and record.get("subtype") == "compact_boundary":
            return index
    return None


def context_after_compaction(transcript_path):
    """(tokens, source) — the context the FIRST request after the last
    compaction carried.  ``(None, reason)`` when it cannot be read yet.

    WHY PostCompact CANNOT MEASURE THIS, AND NEVER COULD.  The transcript is
    append-only and the ``compact_boundary`` record lands AFTER the hook runs.
    MEASURED: the boundary record is stamped after the PostCompact hook runs,
    so ``context_tokens()`` called there walks back PAST
    the boundary to the last PRE-compaction assistant record and returns
    essentially ctx_before again.  That is why no ledger pair had ever
    shrunk, and why the ledger could not answer whether compaction shrinks
    context at all.  The fix is not more care in that hook; the number does not
    exist yet.  It appears only once the session takes its next assistant turn,
    so the measurement is deferred to a later UserPromptSubmit.

    INPUT SIDE ONLY, and the FIRST record after the boundary, not the last.
    input + cache_read + cache_creation of that record IS the size of the first
    post-compaction request.  Taking the FIRST one makes the number STABLE: it
    stops moving the moment that turn lands, so measuring late is still
    measuring the same thing.
    """
    if not transcript_path:
        return (None, "no_transcript_path")
    try:
        size = os.path.getsize(transcript_path)
    except OSError as exc:
        return (None, type(exc).__name__)
    if size <= 0:
        return (None, "empty_transcript")

    window = START_BYTES
    while True:
        start = max(0, size - window)
        try:
            with open(transcript_path, "rb") as handle:
                handle.seek(start)
                raw = handle.read(size - start)
        except OSError as exc:
            return (None, type(exc).__name__)
        lines = raw.split(b"\n")
        if start:
            # The first line of a mid-file tail is a fragment, never a record.
            lines = lines[1:]
        boundary = _last_boundary_index(lines)
        if boundary is not None:
            for line in lines[boundary + 1:]:
                found = usage_from_line(line, carry_forward=False)
                if found is not None:
                    return (found[0], "read_after_boundary")
            # Normal, not an error: the session has not answered yet.
            return (None, "no_turn_since_compaction")
        if start == 0 or window >= MAX_BYTES:
            return (None, "no_boundary_found")
        window *= 2
