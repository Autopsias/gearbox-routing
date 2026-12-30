#!/usr/bin/env python3
"""Stage 2 host-probe runner for /council S02 (ROOM + FOLLOW).

Verifies the exact 40-char git revision SHA and dirty manifest digest, runs real public
continuation probes for Claude, Codex, and Gemini (withheld-code recall, exact session ID,
enforced isolation, zero calls to other guests, and zero-call subprocess replay), and writes
redacted evidence without any conversation content. Stops non-zero for any missing provider.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import secrets
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from follow import ask_in_room, follow_guest  # noqa: E402
from probe_host import (  # noqa: E402
    _enforced_isolation_summary,
    _md_cell,
    _neutral_temp_root,
    _redact_id,
    verify_git_revision,
)
from protocol import parse_strict_json_object  # noqa: E402
from providers import (  # noqa: E402
    DEFAULT_TIMEOUT_S,
    NON_CONFIDENTIAL_TOKEN,
    REPO_ROOT,
    SUPPORTED_GUESTS,
    PrivacyConfig,
)
from room import replay_room  # noqa: E402


def _build_turn1_brief(code: str) -> str:
    return (
        f"Remember this exact synthetic code for my next message: {code}. "
        "Do not repeat the code in this reply. Reply ONLY with the single word ACK."
    )


def _build_turn2_prompt() -> str:
    return "What was the exact synthetic code from my previous message? Reply ONLY with that exact code."


def _check_guest_dir_empty(guest_dir_str: str | None) -> bool:
    if not isinstance(guest_dir_str, str) or not guest_dir_str:
        return False
    p = Path(guest_dir_str)
    try:
        st = os.lstat(p)
    except OSError:
        return False
    if not p.is_dir() or p.is_symlink() or (st.st_mode & 0o077) != 0:
        return False
    return not any(p.iterdir())


def _answer_bytes_sha256(answer: Any) -> str | None:
    if not isinstance(answer, str):
        return None
    return hashlib.sha256(answer.encode("utf-8")).hexdigest()


def _run_subprocess_replay(
    room_id: str, public_repo: Path, state_root: Path, expected_turn_hashes: list[tuple[int, str, str | None]],
) -> tuple[bool, str]:
    cmd = [
        sys.executable,
        str(SCRIPT_DIR / "council.py"),
        "--replay",
        "--room", room_id,
        "--repo-root", str(public_repo),
        "--state-root", str(state_root),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=False)
    if proc.returncode != 0:
        return False, f"FAIL: replay subprocess exited {proc.returncode}"
    try:
        data = parse_strict_json_object(proc.stdout, context="replay subprocess stdout")
    except Exception as exc:  # noqa: BLE001 — fail closed on malformed replay JSON
        return False, f"FAIL: invalid replay JSON ({type(exc).__name__})"
    if data.get("providers_called") != 0:
        return False, f"FAIL: replay reported providers_called={data.get('providers_called')!r}"
    turns = data.get("turns")
    if not isinstance(turns, list) or len(turns) != len(expected_turn_hashes):
        return False, f"FAIL: replay turn count mismatch (got {len(turns) if isinstance(turns, list) else 'non-list'})"
    got: list[tuple[int, str, str | None]] = []
    for t in turns:
        actual_sha = _answer_bytes_sha256(t.get("answer"))
        if actual_sha != t.get("answer_sha256"):
            return False, "FAIL: replay answer bytes do not match stored answer_sha256"
        got.append((int(t["seq"]), str(t["speaker"]), actual_sha))
    if got != expected_turn_hashes:
        return False, "FAIL: replay turn order or original-byte SHA-256 mismatch"
    return True, f"PASS (fresh subprocess, 0 provider calls, {len(turns)} turns matched byte-for-byte)"


def _render_s02_markdown(
    *,
    revision_sha: str,
    dirty_digest: str | None,
    dirty_entries: tuple[str, ...],
    executables: dict[str, str] | None,
    rows: dict[str, dict[str, str]],
    replay_note: str,
    missing: list[str],
) -> str:
    ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    tree_line = "`clean`" if dirty_digest is None else f"`dirty (uncommitted; manifest SHA-256: {dirty_digest})`"
    exe_line = (
        "`default PATH binaries`"
        if not executables
        else "overrides (non-production): " + ", ".join(f"`{k}={_md_cell(Path(v).name)}`" for k, v in sorted(executables.items()))
    )
    lines = [
        "# S02 Host Continuation & Room Replay Evidence (Redacted)",
        "",
        f"- **Timestamp (UTC):** `{ts}`",
        f"- **Verified git revision:** `{revision_sha}`",
        f"- **Working tree state:** {tree_line}",
        f"- **Executables:** {exe_line}",
        f"- **Subprocess replay check:** {_md_cell(replay_note)}",
        f"- **Overall verdict:** `{'PASS' if not missing else 'FAIL'}`",
        "",
        "## Continuation Capability Table",
        "",
        "| Guest | Turn 1 ID (Redacted) | Turn 2 Exact ID Match | Withheld-Code Recall | Zero Other-Guest Calls | Enforced Isolation |",
        "|---|---|---|---|---|---|",
    ]
    for guest in SUPPORTED_GUESTS:
        row = rows[guest]
        lines.append(
            f"| `{guest}` | `{_md_cell(row['id'])}` | {_md_cell(row['id_match'])} | "
            f"{_md_cell(row['recall'])} | {_md_cell(row['zero_others'])} | {_md_cell(row['isolation'])} |"
        )
    lines.extend([
        "",
        "## Redaction & Privacy Guarantee",
        "",
        "- No conversation content, prompt text, raw recall code, or full session ID is recorded in tracked evidence.",
        "- Room state and per-guest working directories were created under a private 0700 state root outside the project.",
    ])
    if dirty_entries:
        lines.extend(["", "## Attested Dirty Working-Tree Entries", ""])
        lines.extend(f"- `{_md_cell(entry)}`" for entry in dirty_entries)
    if missing:
        lines.extend(["", "## Missing or Failed Checks (Stopped)", ""])
        lines.extend(f"- {item}" for item in missing)
    lines.append("")
    return "\n".join(lines)


def _evaluate_guest_continuation(
    *,
    guest: str,
    turn1_res: dict[str, Any],
    room_id: str,
    public_repo: Path,
    state_root: Path,
    privacy: PrivacyConfig,
    code: str,
    models: dict[str, str] | None,
    executables: dict[str, str] | None,
    timeout_s: int,
) -> tuple[dict[str, str], list[str]]:
    problems: list[str] = []
    t1_sid = turn1_res.get("session_id")
    if turn1_res.get("status") != "ok" or not isinstance(t1_sid, str) or not t1_sid.strip() or turn1_res.get("model_verified") is not True:
        problems.append(f"{guest}: turn 1 failed ({turn1_res.get('error_kind')})")
        return {
            "id": "missing",
            "id_match": "FAIL (no turn 1 ID)",
            "recall": "SKIP",
            "zero_others": "SKIP",
            "isolation": _enforced_isolation_summary(guest),
        }, problems

    before_turns = replay_room(room_id, public_repo, state_root=state_root)["turns"]
    f_res = follow_guest(
        room_id,
        public_repo,
        guest,
        _build_turn2_prompt(),
        privacy,
        state_root=state_root,
        model=(models or {}).get(guest),
        executable=(executables or {}).get(guest),
        timeout_s=timeout_s,
    )
    after_replay = replay_room(room_id, public_repo, state_root=state_root)
    new_turns = after_replay["turns"][len(before_turns):]
    zero_others = (
        f_res.get("providers_called") == 1
        and len(new_turns) == 1
        and new_turns[0].get("speaker") == guest
    )
    t2_res = f_res["result"]
    t2_sid = t2_res.get("session_id")
    id_match = t2_res.get("status") == "ok" and t2_sid == t1_sid and t2_res.get("model_verified") is True
    answer = t2_res.get("answer") or ""
    recalled = isinstance(answer, str) and code in answer
    dir_empty = _check_guest_dir_empty(after_replay["guests"].get(guest, {}).get("guest_dir"))

    if not id_match:
        problems.append(f"{guest}: turn 2 session ID or model verification failed ({t2_res.get('error_kind')})")
    if not recalled:
        problems.append(f"{guest}: turn 2 did not recall the withheld code")
    if not zero_others:
        problems.append(f"{guest}: targeted follow-up touched unexpected turns/guests")
    if not dir_empty:
        problems.append(f"{guest}: persistent guest_dir is missing or non-empty")

    return {
        "id": _redact_id(t1_sid),
        "id_match": f"PASS ({t2_res.get('elapsed_s', 0)}s)" if id_match else f"FAIL ({t2_res.get('error_kind')})",
        "recall": "PASS (exact code recalled)" if recalled else "FAIL (code missing)",
        "zero_others": "PASS (1 turn, target only)" if zero_others else "FAIL",
        "isolation": ("PASS; " if dir_empty else "FAIL (dirty guest_dir); ") + _enforced_isolation_summary(guest),
    }, problems


def run_s02_host_probe(
    *,
    repo_root: Path,
    expected_sha: str,
    expected_dirty_digest: str | None = None,
    timeout_s: int = DEFAULT_TIMEOUT_S,
    models: dict[str, str] | None = None,
    executables: dict[str, str] | None = None,
    out_md: Path | None = None,
) -> tuple[bool, str]:
    """Run all Stage 2 S02 continuation checks and return `(all_ok, redacted_markdown)`."""
    revision_sha, dirty_digest, dirty_entries = verify_git_revision(
        repo_root, expected_sha, expected_dirty_digest=expected_dirty_digest,
    )
    missing: list[str] = []
    rows: dict[str, dict[str, str]] = {}
    neutral_tmp = str(_neutral_temp_root())
    with (
        tempfile.TemporaryDirectory(prefix="council-s02-proj-", dir=neutral_tmp) as pub_dir,
        tempfile.TemporaryDirectory(prefix="council-s02-state-", dir=neutral_tmp) as state_parent,
    ):
        public_repo = Path(pub_dir) / "public-council-s02-probe"
        public_repo.mkdir()
        (public_repo / "README.md").write_text("# Public Council S02 Probe\n", encoding="utf-8")  # single-writer: private tempdir
        state_root = Path(state_parent) / "rooms"
        state_root.mkdir(mode=0o700)
        os.chmod(state_root, 0o700)

        privacy = PrivacyConfig(
            brief_approved=True,
            payload_clearance_token=NON_CONFIDENTIAL_TOKEN,
            gemini_approved_projects=(str(public_repo),),
        )
        room_id = f"probe-s02-{secrets.token_hex(4)}"
        recall_code = f"RECALL-{secrets.token_hex(4).upper()}"

        turn1 = ask_in_room(
            room_id, _build_turn1_brief(recall_code), public_repo, list(SUPPORTED_GUESTS), privacy,
            state_root=state_root, models=models, executables=executables, timeout_s=timeout_s,
        )
        for guest in SUPPORTED_GUESTS:
            row, probs = _evaluate_guest_continuation(
                guest=guest, turn1_res=turn1["results"][guest], room_id=room_id,
                public_repo=public_repo, state_root=state_root, privacy=privacy,
                code=recall_code, models=models, executables=executables, timeout_s=timeout_s,
            )
            rows[guest] = row
            missing.extend(probs)

        final_replay = replay_room(room_id, public_repo, state_root=state_root)
        expected_hashes = [
            (int(t["seq"]), str(t["speaker"]), _answer_bytes_sha256(t.get("answer")))
            for t in final_replay["turns"]
        ]
        replay_ok, replay_note = _run_subprocess_replay(room_id, public_repo, state_root, expected_hashes)
        if not replay_ok:
            missing.append(f"replay: {replay_note}")

    report = _render_s02_markdown(
        revision_sha=revision_sha, dirty_digest=dirty_digest, dirty_entries=dirty_entries,
        executables=executables, rows=rows, replay_note=replay_note, missing=missing,
    )
    if out_md is not None:
        out_md.parent.mkdir(parents=True, exist_ok=True)
        out_md.write_text(report, encoding="utf-8")  # single-writer: Stage 2 host evidence output
    return len(missing) == 0, report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Stage 2 host-probe runner for /council S02.")
    ap.add_argument("--expected-sha", required=True, help="Exact 40-char git revision SHA to verify")
    ap.add_argument("--expected-dirty-digest", default=None, help="Exact 64-char SHA-256 of uncommitted manifest (omit when clean)")
    ap.add_argument("--repo-root", default=str(REPO_ROOT), help="Worktree root to verify (must match executing checkout)")
    ap.add_argument("--out-md", default=None, help="Write redacted Markdown evidence here")
    ap.add_argument("--timeout-s", type=int, default=DEFAULT_TIMEOUT_S)
    ap.add_argument("--claude-model", default=None)
    ap.add_argument("--codex-model", default=None)
    ap.add_argument("--gemini-model", default=None)
    ap.add_argument("--claude-exe", default=None)
    ap.add_argument("--codex-exe", default=None)
    ap.add_argument("--gemini-exe", default=None)
    args = ap.parse_args(argv)
    models = {k: v for k, v in (("claude", args.claude_model), ("codex", args.codex_model), ("gemini", args.gemini_model)) if v is not None}
    executables = {k: v for k, v in (("claude", args.claude_exe), ("codex", args.codex_exe), ("gemini", args.gemini_exe)) if v is not None}
    try:
        ok, report = run_s02_host_probe(
            repo_root=Path(args.repo_root), expected_sha=args.expected_sha,
            expected_dirty_digest=args.expected_dirty_digest, timeout_s=args.timeout_s,
            models=models or None, executables=executables or None, out_md=Path(args.out_md) if args.out_md else None,
        )
    except Exception as exc:  # noqa: BLE001 — fail closed on any probe error and print concise stderr
        print(f"HOST PROBE BLOCKED: {exc}", file=sys.stderr)
        return 2
    if args.out_md is None:
        sys.stdout.write(report)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
