#!/usr/bin/env python3
"""Idempotent locked backfill for recent outcomes.ndjson rows.

Usage:
  backfill_outcomes.py [--ledger PATH] [--since ISO] [--plans-roots DIR ...]
                       [--dry-run | --apply]

Options:
  --ledger       Path to outcomes.ndjson (default: outcomes.ledger_path()).
  --since        Only consider rows at or after this ISO-8601 date/timestamp.
  --plans-roots  One or more _plans root directories to index.
  --dry-run      Report planned updates without creating or modifying files.
  --apply        Lock, validate, and atomically rewrite the ledger in place.
"""

import argparse
from bisect import bisect_left
from collections import Counter
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile

_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

import attestation  # noqa: E402
import escalation as esca  # noqa: E402
import outcomes  # noqa: E402
import run_state_io as rsi  # noqa: E402
import safe_json as sj  # noqa: E402
import transcript_find  # noqa: E402

_FAST_INDEX_THRESHOLD = 50


def _iso(value):
    return sj.parse_iso_aware(value.strip().replace("Z", "+00:00")) if isinstance(value, str) and value.strip() else None


def parse_since(value):
    """Parse an ISO-8601 date or timestamp into a timezone-aware datetime."""
    if (dt := _iso(value)) is None:
        raise ValueError(f"invalid --since ISO-8601 date/timestamp: {value!r}")
    return dt


def default_plans_roots():
    """Discover existing _plans roots across gearbox, DeveloperFolder, Orca, and ~/.claude."""
    home = Path.home()
    cands = [home / "your-private-harness/_plans", *sorted(home.glob("DeveloperFolder/*/_plans")),
             *sorted(home.glob("orca/workspaces/*/*/_plans")), home / ".claude/_plans"]
    return list(dict.fromkeys(r for c in cands if c.is_dir() and (r := _canonical_path(c))))


def index_plans(plans_roots):
    """Map (project, plan_slug) -> sorted list of distinct resolved plan directories."""
    by_key = {}
    for root in plans_roots:
        try:
            children = sorted(Path(root).iterdir()) if Path(root).is_dir() else []
        except OSError:
            continue
        for child in children:
            if child.is_dir() and (real := _canonical_path(child)):
                by_key.setdefault((outcomes._project_name(real), outcomes._plan_slug(real)), set()).add(real)  # noqa: SLF001
    return {k: sorted(v) for k, v in by_key.items()}


def _load_dispatches(plan_dir):
    try:
        text = (Path(plan_dir) / "run.ndjson").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    dispatches = {}
    for line in text.split("\n"):
        rec = sj.load_dict(line) if line.strip() else None
        ts = _iso(sj.get_str(rec, "ts")) if rec and rec.get("event") == "dispatch_started" else None
        if ts is not None:
            for sid in sj.get_list(rec, "session_ids", []):
                if isinstance(sid, str) and sid:
                    dispatches.setdefault(sid, []).append(ts)
    return {sid: sorted(vals) for sid, vals in dispatches.items()}


def _parse_ledger_bytes(raw_bytes):
    if not raw_bytes:
        return [], []
    errors = [] if raw_bytes.endswith(b"\n") else ["missing final newline"]
    entries, seen_ids = [], set()
    for idx, line_bytes in enumerate(raw_bytes.splitlines(keepends=True), start=1):
        if not line_bytes.strip():
            entries.append((line_bytes, None))
            continue
        try:
            obj = json.loads(line_bytes.decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError):
            errors.append(f"malformed line {idx}")
            continue
        if not isinstance(obj, dict):
            errors.append(f"non-object line {idx}")
            continue
        rid = sj.get_str(obj, "record_id")
        if not rid or rid in seen_ids:
            errors.append(f"{'duplicate' if rid else 'missing'} record_id at line {idx}")
            continue
        seen_ids.add(rid)
        entries.append((line_bytes, obj))
    return entries, errors


def _validate_event_bounds(events, dispatch_ts, outcome_ts):
    assistant_count = 0
    for ev in events:
        ev_ts = _iso(sj.get_str(ev, "timestamp"))
        if "timestamp" in ev and ev_ts is None:
            return "invalid_event_timestamp"
        if ev_ts is not None and (ev_ts < dispatch_ts or ev_ts > outcome_ts):
            return "pre_dispatch_activity" if ev_ts < dispatch_ts else "post_outcome_activity"
        if ev.get("type") == "assistant":
            msg = sj.get_dict(ev, "message") or {}
            if msg.get("model") not in (None, "<synthetic>"):
                if ev_ts is None or not msg.get("id"):
                    return "incomplete_assistant_message"
                assistant_count += 1
    return None if assistant_count > 0 else "no_assistant_messages"


def _validate_captured_events(events, dispatch_ts, outcome_ts, plan_slug, session_id):
    if not events or _iso(sj.get_str(events[0], "timestamp")) is None:
        return "empty_transcript" if not events else "missing_first_timestamp"
    content = (sj.get_dict(events[0], "message") or {}).get("content")
    prompt = content if isinstance(content, str) else (
        " ".join(c.get("text", "") for c in content if isinstance(c, dict)) if isinstance(content, list) else ""
    )
    if (not re.search(rf"(?<![A-Za-z0-9]){re.escape(session_id)}(?![A-Za-z0-9])", prompt, re.I)
            or plan_slug not in prompt):
        return "prompt_mismatch"
    return _validate_event_bounds(events, dispatch_ts, outcome_ts)


def _read_and_validate_transcript(path, dispatch_ts, outcome_ts, plan_slug, session_id):
    try:
        raw_text = Path(path).read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return None, None, "unreadable_transcript"
    data, events = attestation._load_text(raw_text)  # noqa: SLF001
    if data is not None or events is None:
        return None, None, "invalid_transcript_format"
    if err := _validate_captured_events(events, dispatch_ts, outcome_ts, plan_slug, session_id):
        return None, None, err
    attested, usage = attestation._parse_loaded("claude", None, events)  # noqa: SLF001
    if not attested or not sj.get_str(attested, "model") or not attestation.is_complete_usage(usage):
        return None, None, "incomplete_usage"
    return attested, usage, None


def _transcript_starts(paths):
    starts = []
    for path in paths:
        try:
            with open(path, encoding="utf-8") as fh:
                starts.append(transcript_find._first_prompt(fh.readline())[0])  # noqa: SLF001
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
    return sorted(starts)


def _build_fast_transcript_index():
    root = transcript_find.projects_root()
    paths = [p for pat in transcript_find._GLOBS for p in root.glob(pat)] if root.is_dir() else []  # noqa: SLF001
    return _transcript_starts(paths) if len(paths) > _FAST_INDEX_THRESHOLD else None


def _resolve_receipt_transcript(receipt, row, dispatch_ts, outcome_ts):
    if receipt.get("inline_fix") or receipt.get("backend") not in (None, row.get("backend")):
        return None, True, "contradictory_receipt"
    if (rec_ts := _iso(sj.get_str(receipt, "recorded_at"))) is None or not (dispatch_ts <= rec_ts <= outcome_ts):
        return None, True, "receipt_outside_window"
    explicit, aid = (sj.get_str(receipt, "transcript") or "").strip(), (sj.get_str(receipt, "agent_id") or "").strip()
    if explicit:
        return Path(explicit), True, None
    if aid and aid.lower() != "none":
        found = transcript_find.by_agent(aid)
        return (found, True, None) if found else (None, True, "authoritative_receipt_invalid")
    return None, False, None


def _resolve_row_transcript(plan_dir, row, ordinal, dispatch_ts, outcome_ts, fast_index):
    session_id = sj.get_str(row, "session") or ""
    receipt = rsi.get_receipt(plan_dir, session_id)
    if isinstance(receipt, dict) and receipt.get("generation") == row.get("generation") and receipt.get("attempt") == ordinal:
        path, auth, err = _resolve_receipt_transcript(receipt, row, dispatch_ts, outcome_ts)
        if auth or err:
            return path, auth, err
    if fast_index is not None and ((lo := bisect_left(fast_index, dispatch_ts.timestamp())) >= len(fast_index) or fast_index[lo] >= outcome_ts.timestamp()):
        return None, False, "transcript_not_found"
    found = transcript_find.find(plan_dir, session_id, until_iso=sj.get_str(row, "ts"))
    return (found, False, None) if found else (None, False, "transcript_not_found")


def _initial_eligibility(row, since_dt):
    if (outcome_ts := _iso(sj.get_str(row, "ts"))) is None:
        return False, "invalid_ts"
    if since_dt is not None and outcome_ts < since_dt:
        return False, "before_since"
    if row.get("backend") != "claude" or row.get("inline_fix"):
        return False, ("non_claude_backend" if row.get("backend") != "claude" else "inline_fix")
    usage = sj.get_dict(row, "usage")
    if (row.get("model_ran_source") == outcomes.SOURCE_ATTESTED
            and attestation.is_complete_usage(usage) and usage.get("cost_usd") is not None):
        return False, "already_complete"
    return True, None


def _map_row_dispatch(row, plans_index, dispatch_cache):
    key = (sj.get_str(row, "project") or "", sj.get_str(row, "plan") or "")
    dirs = plans_index.get(key, [])
    if len(dirs) != 1:
        return ("duplicate_plan_identity" if len(dirs) > 1 else "plan_not_found",)
    plan_dir = dirs[0]
    dispatches = dispatch_cache[plan_dir] if plan_dir in dispatch_cache else dispatch_cache.setdefault(plan_dir, _load_dispatches(plan_dir))
    outcome_ts = _iso(sj.get_str(row, "ts")) if dispatches is not None else None
    if dispatches is None or outcome_ts is None:
        return ("unreadable_run_log" if dispatches is None else "invalid_ts",)
    sid = sj.get_str(row, "session") or ""
    prior = [ts for ts in dispatches.get(sid, []) if ts <= outcome_ts]
    if not prior or (len(prior) >= 2 and prior[-2] == prior[-1]):
        return ("no_dispatch_found" if not prior else "ambiguous_dispatch",)
    return (None, plan_dir, len(prior), prior[-1], outcome_ts, (key[0], key[1], sid, len(prior)))


def _canonical_path(path):
    try:
        return Path(path).resolve(strict=True) if path else None
    except OSError:
        return None


def _mark_other_owners(entries, row_meta, eligible_idxs, all_plans, t_to_rows, t_to_owners):
    cand_aids = {p.stem[6:] for p in t_to_rows if p.stem.startswith("agent-")}
    for plan_dir in all_plans:
        for sid, rec in (sj.get_dict(rsi.load_state(plan_dir), "dispatch_receipts") or {}).items():
            if isinstance(rec, dict):
                raw, aid = (sj.get_str(rec, "transcript") or "").strip(), (sj.get_str(rec, "agent_id") or "").strip()
                cand = Path(raw) if raw else (transcript_find.by_agent(aid) if aid in cand_aids else None)
                if (real := _canonical_path(cand)) in t_to_rows:
                    t_to_owners[real].add((plan_dir, sid))
    c_starts = _transcript_starts(t_to_rows)
    for idx, (_, row) in enumerate(entries):
        meta = row_meta.get(idx)
        if idx in eligible_idxs or row is None or row.get("backend") != "claude" or not meta or meta[0] is not None:
            continue
        _, plan_dir, ordinal, d_ts, o_ts, _ = meta
        if (lo := bisect_left(c_starts, d_ts.timestamp())) >= len(c_starts) or c_starts[lo] > o_ts.timestamp():
            continue
        t_path, _, _ = _resolve_row_transcript(plan_dir, row, ordinal, d_ts, o_ts, c_starts)
        if (real := _canonical_path(t_path)) in t_to_rows:
            t_to_rows[real].add(idx)
            t_to_owners[real].add((plan_dir, sj.get_str(row, "session") or ""))


def _collect_shared_transcripts(entries, row_meta, eligible_idxs, all_plans, fast_index):
    resolved_by_idx, t_to_rows, t_to_owners = {}, {}, {}
    for idx in eligible_idxs:
        row, meta = entries[idx][1], row_meta.get(idx)
        if row is None or not meta or meta[0] is not None:
            continue
        _, plan_dir, ordinal, d_ts, o_ts, _ = meta
        t_path, auth, err = _resolve_row_transcript(plan_dir, row, ordinal, d_ts, o_ts, fast_index)
        resolved_by_idx[idx] = (t_path, auth, err)
        if (real := _canonical_path(t_path)) is not None:
            t_to_rows.setdefault(real, set()).add(idx)
            t_to_owners.setdefault(real, set()).add((plan_dir, sj.get_str(row, "session") or ""))
    if t_to_rows:
        _mark_other_owners(entries, row_meta, eligible_idxs, all_plans, t_to_rows, t_to_owners)
    shared = {t for t, idxs in t_to_rows.items() if len(idxs) > 1} | {t for t, ow in t_to_owners.items() if len(ow) > 1}
    return resolved_by_idx, shared


def _process_eligible_row(row, meta, res_counts, resolved_info, shared):
    if meta[0] is not None:
        return None, meta[0], False
    _, plan_dir, _, d_ts, o_ts, dkey = meta
    if res_counts[dkey] != 1:
        return None, "multiple_resolutions_for_dispatch", False
    t_path, auth, err = resolved_info or (None, False, "transcript_not_found")
    if err or (real := _canonical_path(t_path)) is None:
        return None, (err or ("authoritative_receipt_invalid" if auth else "transcript_not_found")), False
    if real in shared:
        return None, "shared_transcript", False
    attested, usage, v_err = _read_and_validate_transcript(real, d_ts, o_ts, outcomes._plan_slug(plan_dir), sj.get_str(row, "session") or "")  # noqa: SLF001
    if v_err:
        return None, ("authoritative_receipt_invalid" if auth else v_err), False
    priced_usage = attestation.ledger_usage({"attested": attested, "usage": usage, "usage_base": None})
    updated = {**row, "model_ran": attested["model"], "model_ran_source": outcomes.SOURCE_ATTESTED,
               "tier_ran": esca.rung_key(attested["model"], row.get("reasoning_ran")), "usage": priced_usage}
    return (None, "unchanged", False) if updated == row else (updated, None, priced_usage.get("cost_usd") is not None)


def _plan_backfill(entries, plans_index, since_dt):
    dispatch_cache, row_meta, res_counts = {}, {}, Counter()
    skipped, eligible_idxs, eligible_plans, all_plans, scanned = Counter(), set(), set(), set(), 0
    for idx, (_, row) in enumerate(entries):
        if row is None:
            continue
        scanned += 1
        row_meta[idx] = meta = _map_row_dispatch(row, plans_index, dispatch_cache)
        if meta[0] is None:
            res_counts[meta[5]] += 1
            all_plans.add(meta[1])
        ok, reason = _initial_eligibility(row, since_dt)
        if not ok:
            skipped[reason] += 1
        else:
            eligible_idxs.add(idx)
            eligible_plans.update((meta[1],) if meta[0] is None else ())
    resolved_by_idx, shared = _collect_shared_transcripts(
        entries, row_meta, eligible_idxs, all_plans, _build_fast_transcript_index(),
    ) if eligible_plans else ({}, set())
    planned = {}
    for idx in sorted(eligible_idxs):
        line_bytes, row = entries[idx]
        new_row, skip_reason, is_priced = _process_eligible_row(row, row_meta[idx], res_counts, resolved_by_idx.get(idx), shared)
        if skip_reason:
            skipped[skip_reason] += 1
        elif new_row is not None:
            new_bytes = (json.dumps(new_row, ensure_ascii=False) + "\n").encode("utf-8")
            planned[row["record_id"]] = (line_bytes, new_bytes, row_meta[idx][5], is_priced)
    priced = sum(1 for _, _, _, p in planned.values() if p)
    return planned, {"scanned": scanned, "eligible": len(eligible_idxs), "updated": len(planned),
                     "priced": priced, "attested_unpriced": len(planned) - priced,
                     "skipped": dict(sorted(skipped.items()))}


def _merge_planned(fresh_entries, planned, plans_index, summary):
    planned_keys = {(dkey[0], dkey[1]) for _, _, dkey, _ in planned.values()}
    d_cache, res_counts = {}, Counter()
    for _, row in fresh_entries:
        if row is not None and (sj.get_str(row, "project") or "", sj.get_str(row, "plan") or "") in planned_keys:
            meta = _map_row_dispatch(row, plans_index, d_cache)
            if meta[0] is None:
                res_counts[meta[5]] += 1
    skipped, out_lines, updated, priced = Counter(summary["skipped"]), [], 0, 0
    for line_bytes, row in fresh_entries:
        item = planned.get(sj.get_str(row, "record_id")) if row is not None else None
        if item is None:
            out_lines.append(line_bytes)
            continue
        orig_bytes, new_bytes, dkey, is_priced = item
        if line_bytes != orig_bytes or res_counts[dkey] != 1:
            skipped["concurrent_modification" if line_bytes != orig_bytes else "multiple_resolutions_for_dispatch"] += 1
            out_lines.append(line_bytes)
        else:
            out_lines.append(new_bytes)
            updated += 1
            priced += int(is_priced)
    return b"".join(out_lines), {**summary, "scanned": sum(1 for _, r in fresh_entries if r is not None),
                                 "updated": updated, "priced": priced, "attested_unpriced": updated - priced,
                                 "skipped": dict(sorted(skipped.items()))}


def _has_symlink_below(raw_abs, prefix):
    try:
        rel = raw_abs.relative_to(prefix)
    except ValueError:
        return True
    return any(prefix.joinpath(*rel.parts[:i]).is_symlink() for i in range(1, len(rel.parts) + 1))


def _match_trusted_root(raw_abs, resolved):
    if resolved == (Path.home() / ".claude/evals/routing/outcomes.ndjson").resolve():
        return any(not _has_symlink_below(raw_abs, b) for b in (Path.home(), Path.home().resolve()))
    return any(resolved.is_relative_to(r.resolve()) and resolved != r.resolve()
               and (not _has_symlink_below(raw_abs, r.resolve()) or not _has_symlink_below(raw_abs, r))
               for r in (Path(tempfile.gettempdir()), Path("/tmp")))


def validate_apply_target(ledger_path):
    """Validate ledger and sibling lock path before any write or lock creation."""
    raw_str, raw = str(ledger_path), Path(str(ledger_path))
    if "\x00" in raw_str or ".." in raw.parts or raw.is_symlink():
        raise ValueError(f"unsafe ledger path: {ledger_path}")
    resolved = (raw_abs := raw if raw.is_absolute() else Path.cwd() / raw).resolve()
    if not _match_trusted_root(raw_abs, resolved) or not resolved.is_file():
        raise ValueError(f"ledger path rejected for apply: {ledger_path}")
    parent, lock_path = resolved.parent.resolve(), Path(str(resolved) + ".lock")
    if lock_path.is_symlink() or not lock_path.resolve().is_relative_to(parent):
        raise ValueError(f"unsafe lock path: {lock_path}")
    return resolved


def _report(mode, target, summary, *, applied=False, errors=None, after_replace_errors=None):
    return {"mode": mode, "ledger": str(target), "applied": applied, **summary,
            "errors": errors or [], "after_replace_errors": after_replace_errors or []}


def _error_report(mode, target, entries, errors):
    return _report(mode, target, {"scanned": sum(1 for _, r in entries if r is not None), "eligible": 0,
                                  "updated": 0, "priced": 0, "attested_unpriced": 0, "skipped": {}}, errors=errors)


def _fsync_dir_safe(parent, after_replace_errors):
    try:
        dir_fd = os.open(str(parent), os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError as exc:
        after_replace_errors.append(f"parent directory fsync failed: {exc}")


def _apply_locked(ledger_path, plans_index, since_dt):
    resolved = validate_apply_target(ledger_path)
    parent, lock_path = resolved.parent.resolve(), Path(str(resolved) + ".lock")
    if not lock_path.resolve().is_relative_to(parent) or not resolved.resolve().is_relative_to(parent):
        raise ValueError("ledger or lock path escapes parent directory")
    snap_entries, snap_errors = _parse_ledger_bytes(resolved.read_bytes())
    if snap_errors:
        return _error_report("apply", resolved, snap_entries, snap_errors)
    planned, summary = _plan_backfill(snap_entries, plans_index, since_dt)
    if not planned:
        return _report("apply", resolved, summary)
    after_replace_errors, applied = [], False
    with open(lock_path, "a+b") as lock_fh:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        try:
            raw_bytes = resolved.read_bytes()
            entries, errors = _parse_ledger_bytes(raw_bytes)
            if errors:
                return _error_report("apply", resolved, entries, errors)
            new_bytes, summary = _merge_planned(entries, planned, plans_index, summary)
            if summary["updated"] > 0 and new_bytes != raw_bytes:
                fd, tmp_name = tempfile.mkstemp(dir=str(parent), prefix=f".{resolved.name}.backfill-", suffix=".tmp")
                tmp_path = Path(tmp_name)
                if not tmp_path.resolve().is_relative_to(parent):
                    os.close(fd)
                    raise ValueError("temp path escapes ledger directory")
                try:
                    with os.fdopen(fd, "wb") as tmp_fh:
                        tmp_fh.write(new_bytes)
                        os.fchmod(tmp_fh.fileno(), stat.S_IMODE(resolved.stat().st_mode))
                        tmp_fh.flush()
                        os.fsync(tmp_fh.fileno())
                    os.replace(tmp_path, resolved)
                    applied = True
                finally:
                    if not applied and tmp_path.exists():
                        tmp_path.unlink(missing_ok=True)
                _fsync_dir_safe(parent, after_replace_errors)
        finally:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
    return _report("apply", resolved, summary, applied=applied, after_replace_errors=after_replace_errors)


def run_backfill(ledger_path, *, since=None, plans_roots=None, apply=False):
    """Run dry-run or locked atomic apply backfill and return the report dict."""
    since_dt = parse_since(since) if since is not None else None
    plans_index = index_plans([Path(r) for r in plans_roots] if plans_roots is not None else default_plans_roots())
    if apply:
        return _apply_locked(ledger_path, plans_index, since_dt)
    entries, errors = _parse_ledger_bytes((target := Path(ledger_path)).read_bytes())
    if errors:
        return _error_report("dry-run", target, entries, errors)
    _, summary = _plan_backfill(entries, plans_index, since_dt)
    return _report("dry-run", target, summary)


def build_parser():
    ap = argparse.ArgumentParser(description="Idempotent locked backfill for recent outcomes.ndjson rows.")
    ap.add_argument("--ledger", default=None, help="Path to outcomes.ndjson (default: outcomes.ledger_path()).")
    ap.add_argument("--since", default=None, help="Only consider rows at or after this ISO-8601 date/timestamp.")
    ap.add_argument("--plans-roots", action="extend", nargs="+", default=None, help="One or more _plans root directories.")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Report planned updates without writing any files.")
    mode.add_argument("--apply", action="store_true", help="Lock, validate, and atomically rewrite the ledger.")
    return ap


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        report = run_backfill(Path(args.ledger) if args.ledger else outcomes.ledger_path(),
                              since=args.since, plans_roots=args.plans_roots, apply=bool(args.apply))
    except (ValueError, OSError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 1 if report.get("errors") or report.get("after_replace_errors") else 0


if __name__ == "__main__":
    raise SystemExit(main())
