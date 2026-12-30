#!/usr/bin/env python3
"""Three specialist reviewers and a refuter, added to the general review at land.

WHY (owner decision). On 16 defects that earlier reviews had missed, three reviewers with
one subject each plus a refuter found 6; one general reviewer found 2. On 16 good diffs they raised
at most 1 false alarm. Trial: `evals/review/run_specialist_trial.py`; record:
`docs/worth-adopting/2026-12-25-claude-code-action.md`.

WHEN. Only with `--specialists`, only at land, only in the FIRST round of a land ledger. A later round
would sample the same code again, and sampling never settles (fleet measure 2026-12-23). From round 2
the general reviewer verifies the specialists' findings, which the ledger holds as open priors.

They only ADD findings. They never clear one, and when they cannot run, the general review decides
alone and the gate prints that they did not run.

Two halves: `add` runs in the gate, `main` is the one child it starts. One child, because
`proc_group` reaps a child's group from the main thread only; the child's own `claude` calls stay in
its group. The child ends that group when it is done, and starts no call once its gate is gone.
"""
from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import safe_json as sj

#: The trial's samples were one-file diffs of 16 KB (25 KB at most); a plan's diff is 139 KB at the
#: median and 25 files. So the change is cut into parts of about this size, never read as one text.
PART_BYTES = 40_000
MAX_FILE_BYTES = 200_000
# shortcut: at most 10 parts (about 400 KB, 40 calls); the rest is named as not covered. Raise it
# when `specialist_review` events in run.ndjson show `not_covered` on ordinary plans.
MAX_PARTS = 10
#: Parts at once; each runs its three specialists together, so 6 `claude` processes at most.
PARTS_AT_ONCE = 2
CALL_S = 180
#: The registry timeout of `llm-review-high` holds two general attempts plus this.
TOTAL_S = 900

#: Prose and data: the general review reads them; the specialists look for code defects.
_PROSE = frozenset((".md .mdx .txt .rst .html .svg .xml .json .jsonl .ndjson .csv .tsv .lock .snap .map .log "
                    ".patch .diff .ipynb").split())
_TEST = re.compile(r"(^|/)(tests?|__tests__|fixtures)/|(^|/)(test_|conftest)[^/]*$|[._-](test|spec)\.[^/.]+$")
_FENCE = re.compile(r"```(?:json)?\s*")
_SEVERITY = ("high", "medium", "low")
# The caller's session must not steer the reviewers (the trial cleared the same names).
_SESSION_ENV = ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "ANTHROPIC_MODEL", "CLAUDE_MODEL")

_ANSWER = (
    "You have NO tools or shell access; do NOT emit tool calls. Analyze the diff text directly.\n"
    "Return ONLY a JSON array inside a ```json fenced block (use [] if no blocking defect).\n"
    'Each item must have keys: "file" (repo-relative path), "line" (integer new-file line), '
    '"severity" ("high" or "medium"), "summary" (1-2 concrete sentences naming the bug and mechanism).\n'
    "Strict bar: report ONLY concrete defects visible in the diff; refute speculative or style issues first."
)

# The subjects and the refuter are the trial's own words: other words would be an untested reviewer.
SPECIALISTS = {
    "input_parser": (
        "Specialist lens: INPUT, PARSER, AND SHELL SPELLING DEFECTS.\n"
        "Inspect ONLY for: CLI/flag/option parsing bugs (clustered flags, missing variants, shell "
        "control keywords, quoting/escaping), wrong error-code classification, bad defaults, "
        "and config/schema parsing misses. Ignore style and issues outside this lens.\n" + _ANSWER),
    "state_ordering": (
        "Specialist lens: STATE, ORDERING, AND CONCURRENCY INVARIANTS.\n"
        "Inspect ONLY for: non-atomic writes or truncation before encoding/validation fails, "
        "stamp/checkpoint advancing before output succeeds, concurrent overwrite across generations "
        "or locks, stale/wrong hash or cache keys, and overly broad cleanup. Ignore style.\n" + _ANSWER),
    "silent_contract": (
        "Specialist lens: SILENT-GREEN, PROXY, AND CALLER CONTRACT DEFECTS.\n"
        "Inspect ONLY for: checks reporting covered/pass when nothing was probed or wrong field read, "
        "proxy comparisons substituting for real bounds, recording authored/default values instead of "
        "actual runtime values, fixture/demo defaults leaking, and caller contract mismatches.\n" + _ANSWER),
}
REFUTER = (
    "Adversarial refutation verifier for candidate findings from 3 specialist passes over one diff.\n"
    "Try to REFUTE each candidate strictly from the diff. Drop speculative, stylistic, contradicted, "
    "duplicate, or unsupported findings. Keep ONLY concrete blocking defects visible in the diff.\n"
    + _ANSWER + "\n"
    # Added to the trial's words: at land a HIGH finding stops the plan, so the rating must mean that.
    'Rate "high" ONLY when normal use can reach the defect and it loses or leaks data, gives a wrong '
    'result, crashes, or lets a check pass that must fail. Rate every other real defect "medium".'
)


def parts(diff):
    """-> (groups, not_covered). A group is a list of `(path, text)` of about PART_BYTES. Code comes
    first and tests last, so the limit on parts drops tests before code."""
    files, left_out = [], []
    body = diff.split("\n=== DELETED FILES", 1)[0]
    for text in re.split(r"(?m)^(?=diff --git )", body):
        if not text.startswith("diff --git ") or "\n@@" not in text:
            continue                                    # a preamble, a pure rename, a binary file
        m = re.match(r'diff --git "?a/.*? "?b/(.*?)"?\n', text)
        path = m[1] if m else text.split("\n", 1)[0]
        if os.path.splitext(path)[1].lower() in _PROSE:
            continue
        if len(text.encode()) > MAX_FILE_BYTES:
            left_out.append(f"{path} (over {MAX_FILE_BYTES // 1000} KB)")
            continue
        files.append((path, text))
    files.sort(key=lambda f: bool(_TEST.search(f[0])))  # stable: the diff's own order inside each half
    groups, size = [], 0
    for path, text in files:
        n = len(text.encode())
        if not groups or size + n > PART_BYTES:
            groups.append([])
            size = 0
        groups[-1].append((path, text))
        size += n
    left_out += [f"{path} (over {MAX_PARTS} parts)" for g in groups[MAX_PARTS:] for path, _ in g]
    return groups[:MAX_PARTS], left_out


def findings_in(answer):
    """The answer's findings, or None when it is not the JSON array that was asked for.

    Each fence is tried up to the LAST one: a finding can quote a fence of its own (this file does)."""
    text = answer or ""
    end = text.rfind("```")
    for raw in [text[m.end():end] for m in _FENCE.finditer(text) if m.end() <= end] or [text]:
        wrapped = sj.load_dict('{"findings":' + raw.strip() + "}")
        items = wrapped.get("findings") if wrapped and len(wrapped) == 1 else None
        if isinstance(items, list):
            ok = all(isinstance(f, dict) and isinstance(f.get("file"), str) and isinstance(f.get("summary"), str)
                     and f.get("severity") in _SEVERITY for f in items)
            return items if ok else None
    return None


def ask(prompt, stop_at):
    """-> (findings or None, dollars, why). Two tries. The trial's own command line."""
    argv = ["claude", "-p", "--model", "sonnet", "--effort", "medium", "--output-format", "json",
            "--tools", "", "--setting-sources", "", "--no-session-persistence", "--strict-mcp-config"]
    env = {k: v for k, v in os.environ.items() if k not in _SESSION_ENV}
    usd, why = 0.0, ""
    for _ in range(2):
        if time.monotonic() > stop_at or os.getppid() == 1:  # 1: the gate was killed, nobody reads this
            return None, usd, why or "no time left"
        with tempfile.TemporaryDirectory(prefix="specialist-review-") as cwd:
            try:
                p = subprocess.run(argv, input=prompt, capture_output=True, text=True, cwd=cwd, env=env,
                                   timeout=CALL_S, check=False)
            except (OSError, subprocess.TimeoutExpired) as exc:
                why = type(exc).__name__
                continue
        data = sj.load_dict(p.stdout) or {}
        cost = data.get("total_cost_usd")
        usd += cost if isinstance(cost, (int, float)) else 0.0
        if p.returncode or not data or data.get("is_error"):
            why = f"claude exit {p.returncode} {str(data.get('subtype') or p.stderr or '').strip()[-120:]}"
            continue
        found = findings_in(data.get("result"))
        if found is not None:
            return found, usd, ""
        why = "answer is not the JSON array"
    return None, usd, why


def _review_part(number, shown, rule, stop_at):
    """The three specialists on one part, then its refuter. A part is finished before the next one
    starts, so a slow service costs the last parts and never the check of the first ones."""
    out: dict[str, Any] = {"candidates": 0, "findings": [], "errors": [], "usd": 0.0}
    raised = []
    with ThreadPoolExecutor(len(SPECIALISTS)) as pool:
        answers = pool.map(lambda words: ask(words + shown, stop_at), SPECIALISTS.values())
        for name, (found, usd, why) in zip(SPECIALISTS, answers):
            out["usd"] += usd
            raised += found or []
            if found is None:
                out["errors"].append(f"{name} on part {number}: {why}")
    if not raised:
        return out
    out["candidates"] = len(raised)
    kept, usd, why = ask(f"{REFUTER}{rule}\n\n## Candidate findings\n```json\n{json.dumps(raised, indent=1)}\n```{shown}",
                         stop_at)
    out["usd"] += usd
    if kept is None:
        # Unchecked candidates are shown and recorded. `info` stops no plan, whatever the severity floor.
        out["errors"].append(f"refuter on part {number}: {why}")
        kept = [{**f, "severity": "info", "rule": "none",
                 "summary": f"(rated {f['severity']}, the refuter did not check this) {f['summary']}"} for f in raised]
    out["findings"] = kept
    return out


def review(diff, blocking_rule="", seconds=TOTAL_S):
    """Every part of the change, code first, inside `seconds`."""
    stop_at = time.monotonic() + seconds - CALL_S - 20  # the last call may start here
    groups, left_out = parts(diff)
    rule = ""
    if blocking_rule:
        import llm_review_args as review_args
        rule = review_args.blocking_rule_block(blocking_rule, len(blocking_rule) + 1)
    # A plain fence, not `untrusted_block`: that one turns `===` into dashes, which breaks JavaScript.
    # Text in the diff that steers a specialist can only lose an ADDED finding, never clear one.
    shown = ["\n\n## Diff\n```diff\n" + "\n".join(text for _, text in g) + "\n```\n" for g in groups]
    with ThreadPoolExecutor(PARTS_AT_ONCE) as pool:
        done = list(pool.map(lambda n: _review_part(n + 1, shown[n], rule, stop_at), range(len(groups))))
    return {"parts": len(groups), "files": sum(map(len, groups)), "not_covered": left_out,
            "candidates": sum(d["candidates"] for d in done), "findings": [f for d in done for f in d["findings"]],
            "errors": [e for d in done for e in d["errors"]], "usd": round(sum(d["usd"] for d in done), 4)}


def _say(got, seconds):
    lines = [f"[specialists] {got['files']} code file(s) in {got['parts']} part(s): {got['candidates']} "
             f"candidate(s), {len(got['findings'])} kept after the refuter, {seconds:.0f} s"]
    if got["not_covered"]:
        lines.append(f"[specialists] NOT COVERED, the general review alone read: {', '.join(got['not_covered'])}")
    if got["errors"]:
        lines.append(f"[specialists] INCOMPLETE: {'; '.join(got['errors'])}")
    return "\n".join(lines)


def _refused_under_codex(args, diff):
    """Why Claude may not read this diff, or "". The routing policy names the one repository whose
    source a Claude call may read when Codex built the plan; its text passes the same secret scan."""
    if getattr(args, "harness", None) != "codex":
        return ""
    import scoped_claude_review as scr
    import verifier_park as vpk
    from egress import _text_hit

    if not scr.approved(vpk._ssot_path(), args.cwd):
        return "Codex built this plan and the routing policy does not let Claude read this repository"
    return "the secret scan refused the diff" if _text_hit(diff, "claude-review.txt") else ""


def _added(finding):
    """Only the fields a NEW finding may carry: a `prior_id` would claim to settle an old one."""
    line = finding.get("line")
    return {"file": finding["file"], "line": line if isinstance(line, int) else None,
            "severity": finding["severity"], "summary": finding["summary"], "category": "specialist",
            **{k: str(finding[k]) for k in ("rule", "impact") if finding.get(k) is not None}}


def add(args, led, diff_file, data, untagged):
    """The gate's answer with the specialists' findings in its array, or `data` unchanged."""
    import llm_review_ledger as ledger
    import proc_group as pg
    import review_context
    import run_state_io as rsi

    if not (getattr(args, "specialists", False) and args.session.strip() == review_context.LAND):
        return data
    if led is None or led.attempt != 1:                 # no ledger, no proof that this is round one
        return data
    t0 = time.monotonic()
    got: dict[str, Any] | None
    try:
        if not diff_file:
            raise ValueError("the gate has no diff file")
        diff = Path(diff_file).read_text(encoding="utf-8", errors="replace")
        if refused := _refused_under_codex(args, diff):
            raise ValueError(refused)
        left = TOTAL_S - (time.monotonic() - t0)        # the secret scan above took its share
        proc = pg.run([sys.executable, os.path.abspath(__file__)], timeout=max(left, 1),
                      input=json.dumps({"diff": diff, "blocking_rule": args.blocking_rule, "seconds": left}))
        got = sj.load_dict(proc.stdout)
        if proc.returncode or got is None:
            raise ValueError(f"exit {proc.returncode}: {(proc.stderr or '').strip()[-200:]}")
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        reason = f"over {TOTAL_S} s" if isinstance(exc, subprocess.TimeoutExpired) else str(exc)
        got = {"parts": 0, "files": 0, "not_covered": [], "candidates": 0, "findings": [], "errors": [reason], "usd": 0.0}
        print(f"[specialists] DID NOT RUN, the general review decides alone: {reason}")
    else:
        print(_say(got, time.monotonic() - t0))
    try:
        rsi.log_event(args.plan_dir.strip(), "specialist_review", session_ids=[review_context.LAND],
                      seconds=round(time.monotonic() - t0, 1), kept=len(got["findings"]),
                      high=sum(f.get("severity") == "high" for f in got["findings"]),
                      **{k: got[k] for k in ("parts", "files", "not_covered", "candidates", "errors", "usd")})
    except OSError as exc:                              # a full disk must not cost the verdict
        print(f"[specialists] the run record was not written: {exc}")
    if not got["findings"]:
        return data
    text = str(data.get("result") or "")
    # The gate reads the LAST array, so every finding of the general review must be in it: the
    # objects, and the plain strings or `file:line` lines, which count and block without a tag.
    general = ledger.findings_array(text) + [f["summary"] for f in untagged(text)]
    merged = json.dumps(general + [_added(f) for f in got["findings"]], indent=1)
    # A backtick stands only inside a string here; its escape keeps the text and cannot end the fence.
    return {**data, "result": f"{text}\n\nThe same list with the specialists' findings:\n```json\n"
                              + merged.replace("`", "\\u0060") + "\n```"}


def main():
    given = sj.load_dict(sys.stdin.read())
    if given is None:
        print("no input", file=sys.stderr)
        return 2
    seconds = given.get("seconds")
    try:
        print(json.dumps(review(str(given.get("diff") or ""), str(given.get("blocking_rule") or ""),
                                seconds if isinstance(seconds, (int, float)) else TOTAL_S)), flush=True)
    finally:                                                # also when the gate is gone and its pipe closed
        if os.getpgid(0) == os.getpid():                    # own group (proc_group made it): end helpers of a
            signal.signal(signal.SIGTERM, signal.SIG_IGN)   # `claude` that was cut at CALL_S
            os.killpg(0, signal.SIGTERM)
    return 0


if __name__ == "__main__":
    sys.exit(main())
