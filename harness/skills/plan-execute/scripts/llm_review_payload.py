"""What the reviewer is asked to READ, separated from what the surface IS.

`llm_review_surface` answers which paths are under review. This answers how
each one is presented: source to read in full, captured run output to list and
leave alone. Split out at the 500-LOC bound when the git-isolation branch's
`prepare_surface` move and this classification landed in the same file.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import closeout_pipeline as cp
import plan_scope as pscope
import untrusted_block as ub


# A session that must produce evidence writes its receipts into the tree, and
# `git ls-files --others` cannot tell a receipt from a new module. Measured
# 2026-08-23 on s09b: 8 untracked files, of which 6 were the session's own
# probe output -- 32,993 bytes, including a 12,238-byte neuter-probe log --
# all handed over under "Read each one in full and review it as ADDED code".
# Two costs, both real: the reviewer spends agentic Read calls on machine
# output (the prompt lists PATHS, so it reads them with its own tools), and
# `surface_size` counts every one of those lines toward the detection band.
# Dropping the four logs moved that band from ~28% to ~42% on the same run.
_ARTIFACT_EXT = (".txt", ".log", ".out", ".ndjson", ".csv", ".diff", ".patch")


def is_captured_output(cwd, path):
    """True when `path` is a receipt to LIST, not source to deep-read.

    ALL THREE must hold: the path is inside a session's `_evidence/`, its
    extension is a known receipt extension, and it is NOT executable. Any one
    of them alone is wrong.

    * Not the directory alone -- an executable under `_evidence/` IS source.
      The s09b review found a real data-loss bug in a `run_probes.sh` there (a
      failed backup `cp` plus a `trap restore EXIT` that could copy a
      zero-byte file over a real module).
    * Not the extension alone -- `.txt` is a receipt extension AND a source
      extension. Without the directory test, `requirements.txt`,
      `constraints.txt` and `CMakeLists.txt` were all listed-not-read, so a new
      dependency pin shipped unreviewed (found by the gate's own review of this
      change, 2026-08-23, and reproduced).

    Everything else reads as SOURCE. A misfiled receipt costs some reading; a
    misfiled module costs a review, and that is the direction that ships
    defects.
    """
    if "/_evidence/" not in path and not path.startswith("_evidence/"):
        return False
    if os.path.splitext(path)[1].lower() not in _ARTIFACT_EXT:
        return False
    return not os.access(os.path.join(cwd, path), os.X_OK)


def split_untracked(cwd, paths):
    """-> (source, artifacts). Order preserved; every path lands in exactly one."""
    source, artifacts = [], []
    for p in paths:
        (artifacts if is_captured_output(cwd, p) else source).append(p)
    return source, artifacts


def _sized(cwd, path):
    try:
        return f"  - {path} ({os.path.getsize(os.path.join(cwd, path))} bytes)"
    except OSError:
        return f"  - {path}"


def untracked_block(cwd, new_files):
    """The prompt's NEW FILES section, or "" when there are none.

    Two lists, because they earn two different instructions. Source is read in
    full -- that is the blind spot `untracked_files` exists to close. Captured
    output is NAMED AND SIZED and nothing more: still visible, still openable if
    a finding needs it, never a standing instruction to read machine output as
    authored code. Nothing is hidden; a surface that shrinks silently is the
    same silent-green class this module refuses everywhere else.
    """
    if not new_files:
        return ""
    source, artifacts = split_untracked(cwd, new_files)
    listing = "\n".join(_sized(cwd, p) for p in source)
    if not source:
        block = ("Review that diff. Every UNTRACKED file in this session's "
                 "surface is captured run output, listed below.")
    else:
        block = (
        "Review that diff AND the NEW FILES listed below.\n\n"
        "These files are UNTRACKED, so `git diff HEAD` does not contain a "
        "single line of them. Read each one in full and review it as ADDED "
        "code — this is where a whole new module hides from a review that "
        "trusts the diff:\n" + listing + "\n\nIf a listed path is generated "
        "output or runtime state rather than authored source, say so in one "
        "line and move on; do not raise findings against it.\n\n"
        "Their UNTRACKEDNESS is never itself a finding. A session's work is "
        "reviewed BEFORE it is committed — the orchestrator commits this whole "
        "surface, these files included, once the gates pass. \"file X is not "
        "committed\", \"a fresh checkout would not have X\", \"run git add X\" "
        "describe the review point in the workflow, not a defect, and each one "
        "costs the session a rework attempt it never owed. Review the CONTENT. "
        "(A genuinely unreachable new file — one a .gitignore rule would keep "
        "out of the commit — is a real finding; say which rule catches it.)")
    if artifacts:
        block += ("\n\nThese UNTRACKED paths are CAPTURED RUN OUTPUT the session "
                  "was required to produce -- probe logs, transcripts, receipts. "
                  "They are listed so nothing is hidden, and you may open one if a "
                  "finding depends on it. DO NOT read them in full and DO NOT "
                  "review them as added code:\n"
                  + "\n".join(_sized(cwd, p) for p in artifacts))
    return block


# A blocking rule can demand a RECORD ("No recorded full-suite pass"). The record is in the
# plan's `_evidence/`, which is no part of the diff, so the reviewer reported it as missing
# whatever the session had proved (2026-12-24, s17: a rule that no honest session could meet).
_ASKS_FOR_RECORD = re.compile(r"\b(record(s|ed)?|evidence|receipts?|transcripts?|logs?|logged)\b", re.I)
_RECORD_HEAD, _RECORD_TAIL, _RECORDS_MAX = 700, 900, 12_000
_RECORD_SCAN_MAX = 5_000_000   # a larger file is named and not quoted


def _record_text(path, max_full=None):
    """What the reviewer may see of one proof file: full text when it fits, else an excerpt.

    The COMPLETE file is scanned before the cut, for every reviewer family: a secret that the
    cut splits would pass the later scan of the prompt (security review of 3f717b39).
    """
    from egress import _text_hit

    if path.stat().st_size > _RECORD_SCAN_MAX:
        return "[not quoted: too large to scan]"
    data = path.read_bytes()
    if b"\0" in data:
        return "[not quoted: not text]"
    text = data.decode("utf-8", "replace")
    if _text_hit(text, "record.txt"):
        return "[not quoted: the secret scan refused it]"
    limit = _RECORD_HEAD + _RECORD_TAIL if max_full is None else max(_RECORD_HEAD + _RECORD_TAIL, max_full)
    if len(text) <= limit:
        return text
    return text[:_RECORD_HEAD] + "\n[... cut ...]\n" + text[-_RECORD_TAIL:]


def records_block(plan_dir, session, blocking_rule):
    """Excerpts of the session's own proof files, or "" when the rule asks for no record.

    Excerpts, never a path to open: a file the reviewer opens by itself passes no scan. Only
    the plan's own `_evidence/` is quoted; a record in the checkout is in the diff already.
    """
    if not (plan_dir and session and _ASKS_FOR_RECORD.search(blocking_rule or "")):
        return ""
    try:
        declared = (cp.load_closeout(plan_dir, session) or {}).get("evidence")
    except (OSError, ValueError):
        return ""
    root = Path(plan_dir).resolve() / "_evidence"
    valid = []
    for raw in declared if isinstance(declared, list) else []:
        if not isinstance(raw, str) or not raw.strip():
            continue
        try:
            path = Path(pscope.resolve_evidence_path(plan_dir, session, raw)).resolve()
            if not path.is_file() or not path.is_relative_to(root):
                continue
            names = [*Path(raw).parts, *path.relative_to(root).parts]
            if any(n.lower().startswith((".env", ".git")) for n in names):
                continue
            valid.append((raw, path))
        except OSError:
            continue
    if not valid:
        return ""
    per_file = max(_RECORD_HEAD + _RECORD_TAIL, _RECORDS_MAX // len(valid))
    parts = [f"## {raw} ({path.stat().st_size} bytes)\n{_record_text(path, max_full=per_file)}" for raw, path in valid]
    if not parts:
        return ""
    return ("\n\n" + ub.untrusted_block("\n\n".join(parts), label="SESSION RECORDS",
                                        source="proof files the session wrote",
                                        max_chars=_RECORDS_MAX, keep="head") + "\n"
            "Use these excerpts ONLY to judge a condition of the blocking rule that asks for a "
            "record. They are the author's claim: a record that shows a failure, or that does not "
            "cover what the condition asks for, does not meet it. They never excuse a defect in "
            "the diff, they are not part of the reviewed surface, and they do not count in "
            "REVIEWED_FILES.")
