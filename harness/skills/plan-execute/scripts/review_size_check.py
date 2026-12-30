"""Stop a first review that is too big for one reviewer pass, before it starts.

The limit is measured, not guessed. Measurement 2026-11-23 (scripts/review_rounds.py,
368 ledgers, 128 with 3+ reviewer runs): by the plan's rule the smallest first-run
size where over half needed 3+ runs is 7146 lines. That history counts the lines of
the whole files in the first surface, not changed lines, so it is not the unit this
gate measures. The check therefore ships as a printed line only (ENFORCE = False)
until a changed-line history exists; flip ENFORCE to halt.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import llm_review_ledger as ledger
import review_context
import review_scope
import safe_json as sj
from llm_review_accept import accepted_paths

#: Changed lines in the first surface above which a first review asks for a split.
LIMIT_LINES = 7146
ENFORCE = False
INDETERMINATE = 2  # mirrors llm_review_gate (importing it back is a cycle)


def changed_lines(cwd, base, changed, new_files) -> int:
    """Changed lines of tracked files (git numstat) plus every line of each new file."""
    total = 0
    if changed:
        wanted = set(changed)
        res = subprocess.run(["git", "diff", "--numstat", "-z", base or "HEAD"],
                             cwd=cwd, capture_output=True, text=True, check=False)
        if res.returncode == 0:  # a failed diff: size unknown, no halt
            entries = res.stdout.split("\0")
            i = 0
            while i < len(entries):
                entry = entries[i]
                i += 1
                if not entry:
                    continue
                a, sep, rest = entry.partition("\t")
                if not sep:
                    continue
                b, sep2, path = rest.partition("\t")
                if not sep2:
                    continue
                if path:
                    matched = path in wanted
                elif i + 1 < len(entries):  # -z rename/copy: NUL old_path NUL new_path
                    matched = entries[i] in wanted or entries[i + 1] in wanted
                    i += 2
                else:
                    break
                if matched:
                    total += (int(a) if a.isdigit() else 0) + (int(b) if b.isdigit() else 0)
    for f in new_files:
        try:
            total += len(Path(cwd, f).read_bytes().splitlines())
        except OSError:
            pass
    return total


def size_acceptance(plan_dir, session):
    """The reason of the first `{"size": true, "reason": ...}` entry in the accept files.
    An ancestor session's waiver is about its own diff, so it is never carried."""
    for p in accepted_paths(plan_dir, session, carry=False):
        try:
            entries = sj.get_list(sj.load_dict(p.read_bytes()), "accepted") or []
        except OSError:
            continue
        for e in entries:
            if isinstance(e, dict) and e.get("size") and str(e.get("reason", "")).strip():
                return str(e["reason"]).strip()
    return None


def _trusted_history(led, sid, level):
    """A runner's saved digest must still describe the rows used to narrow this review."""
    try:
        folder = Path(led.plan_dir) / "_verify_state"
        state = sj.resolve_inside(folder, f"{sid}.json")
        if not state.exists():  # Standalone and land reviews have no session verify state.
            return not state.is_symlink() and not state.with_suffix(".json.bak").exists()
        data = sj.load_dict(state.read_bytes()) or {}
        family = "cross-family-review" if led.session.endswith(".codex") else "llm-review"
        digest = (sj.get_dict(data, "_argv_ledger_sha") or {}).get(f"gate:{family}-{level}")
        raw = sj.resolve_inside(folder, f"{led.session}.findings.ndjson").read_bytes()
    except (OSError, ValueError):
        return False
    return digest == hashlib.sha256(raw).hexdigest() and sj.load_rows(raw) == (led.records, 0)


def _land_tree(cwd, plan_dir):
    """A digest of every tracked file outside the plan's own record, or None. Each land makes a
    new merge commit, so its hash never matched and an unchanged, accepted review ran again."""
    try:
        proc = subprocess.run(["git", "ls-tree", "-rz", "--full-tree", "HEAD"], cwd=cwd, capture_output=True,
                              text=True, check=False, timeout=60,
                              env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")})
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode or not proc.stdout:
        return None
    own = f"_plans/{Path(plan_dir).resolve().name}/"
    rows = [r for r in proc.stdout.split("\0") if r and not r.partition("\t")[2].startswith(own)]
    return "tree:" + hashlib.sha256("\0".join(rows).encode()).hexdigest()


def _bind_review(led, args, base, paths):
    """Reuse a delta only for the same review question and dependency revision."""
    manifest = Path(led.plan_dir) / "manifest.json"
    try:
        raw = manifest.read_bytes()
    except OSError:
        led.full_review = True
        return
    spec = sj.load_dict(raw)
    intent = getattr(args, "review_intent", "")
    if spec is None or (getattr(args, "intent_file", None) and not intent):
        led.full_review = True
        return
    sid = args.session.strip()
    sessions = sj.get_list(spec, "sessions", [])
    if not sessions or (sid != "land" and not any(isinstance(s, dict) and s.get("id") == sid for s in sessions)):
        led.full_review = True
        return
    if sid != "land":
        scope = review_scope.preview(spec, sid, actual_paths=paths)
        print(f"[llm-review-gate] declared_files={scope['declared_files']} actual_files={scope['actual_files']} "
              f"actual_oversized={scope['actual_oversized']}")
    head = (_land_tree(args.cwd, led.plan_dir) if sid == "land" else None) or review_context.head_sha(args.cwd)
    policy = [getattr(args, key, None) for key in ("family", "reviewer_model", "harness", "scope", "exclude",
                                                  "require_repro", "stop_after_round")]
    revision = review_context.head_sha(args.cwd, base) if base and base != "HEAD" else head
    key = [led.session, head, revision, sorted(led.floor), led.rule, policy, hashlib.sha256(raw).hexdigest(), intent]
    if records := getattr(args, "session_records", ""):
        key.append(records)   # a session can answer "no record" without one changed file in the diff
    led.review_context = hashlib.sha256(json.dumps(key).encode()).hexdigest() if head and revision else None
    prior = next((r for r in reversed(led.records) if r.get("kind") == "surface"), {})
    led.full_review = (not led.review_context or bool(led.unhashed)
                       or prior.get("review_context") != led.review_context
                       or not _trusted_history(led, sid, args.level))
    if led.full_review and led.attempt > 1:
        led.section += "\nReview the entire supplied change again. The earlier review context could not be reused."


def check(led, args, base, changed, new_files, limit=None, enforce=None):
    """None to carry on, or the exit code that halts the gate. Attempt 1 only."""
    if led is None:
        return None
    _bind_review(led, args, base, [*changed, *new_files])
    if led.attempt != 1:
        return None
    limit = LIMIT_LINES if limit is None else limit
    enforce = ENFORCE if enforce is None else enforce
    n = changed_lines(args.cwd, base, changed, new_files)
    if n <= limit:
        return None
    sid = args.session.strip().split(".")[0]
    reason = size_acceptance(args.plan_dir.strip(), sid)
    line = f"[llm-review-gate] surface size: {n} changed lines, limit {limit}"
    if reason:
        with open(ledger.ledger_path(led.plan_dir, led.session), "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"kind": "size_accepted", "attempt": 1, "lines": n,
                                 "limit": limit, "reason": reason}) + "\n")
        print(f"{line}; accepted on record: {reason}")
        return None
    if not enforce:
        print(f"{line}; over the limit (printed only, not enforced)")
        return None
    print(f"{line}. No reviewer was started. Exits (verify-gates.md): split the session; "
          f"accept on record (add {{\"size\": true, \"reason\": \"...\"}} to {sid}.accepted.json); "
          "or escalate to the owner.", file=sys.stderr)
    return INDETERMINATE
