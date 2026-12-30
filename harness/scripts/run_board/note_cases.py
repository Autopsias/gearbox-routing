#!/usr/bin/env python3
"""Measure note search methods on real historical cases without printing or storing private text.

A case is a moment when an agent opened a memory note itself (Read, or Bash with cat/sed/head).
Three rules hold: (1) a note is its project folder and file name; (2) exact copies in a second
project count as one note; (3) a note modified after the case (mtime >= case_ts - 60) does not count.

Cases split in half by time: choose on the older half, report on the newer half (>= 40 cases).
Bar on a 3-event run (case + 2 nearest in time, round-robin top 5): >= 50%, < 10 s, < $0.02.
"""
import argparse
import collections
import concurrent.futures
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import notes  # noqa: E402
from history import sj  # noqa: E402

NOTE_REF = re.compile(r"projects/([^/\"' ]+)/memory/([A-Za-z0-9_.-]+)\.md")
BASH_READ = re.compile(r"\b(?:cat|sed -n|head)\b")
MIN_QUERY_CHARS = 30
BAR_HIT_RATE, BAR_MAX_SECONDS, BAR_MAX_USD = 0.50, 10.0, 0.02
DEFAULT_DAYS, DEFAULT_MAX_USD, MODEL_TIMEOUT_S = 7.0, 3.0, 60

PICK_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["picks"],
    "properties": {"picks": {"type": "array", "items": {"type": "integer"}}},
}
SYSTEM_PROMPT = (
    "You predict which memory notes an agent or coordinator needs for this tab right now. "
    "Given the tab's project, the human's last message, the tab's latest message, and numbered "
    "candidate notes sorted with stronger keyword matches first, pick at most 5 candidate numbers "
    "most likely to hold relevant facts, rules, decisions, or references. Return their integers in picks, best first."
)


def _epoch(ts_str: str) -> float | None:
    try:
        return datetime.fromisoformat(ts_str.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _all_note_birth(home: Path) -> tuple[dict[Path, Path], dict[Path, float]]:
    """Map every memory file across all projects to its earliest exact copy (for lost-case counts)."""
    root = home / ".claude" / "projects"
    if not root.is_dir():
        return {}, {}
    files = []
    for proj_dir in root.iterdir():
        mem = proj_dir / "memory"
        if not mem.is_dir():
            continue
        for md in mem.iterdir():
            if md.suffix == ".md" and md.name != "MEMORY.md" and md.is_file():
                try:
                    files.append((md.stat().st_mtime, str(md), md))
                except OSError:
                    continue
    files.sort()
    same_all, born_all, by_key = {}, {}, {}
    for mtime, _, path in files:
        try:
            raw = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        key = (path.name, raw)
        first = by_key.get(key)
        if first is not None:
            same_all[path] = first
            continue
        same_all[path], born_all[path], by_key[key] = path, mtime, path
    return same_all, born_all


def _extract_typed(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(b.get("text") or "" for b in content if isinstance(b, dict))
    return ""


def _tool_refs(block: dict) -> list[tuple[str, str]]:
    name = block.get("name")
    if name not in ("Read", "Bash"):
        return []
    payload = json.dumps(block.get("input") or {})
    if name == "Bash" and not BASH_READ.search(payload):
        return []
    refs = [(m.group(1), m.group(2)) for m in NOTE_REF.finditer(payload)]
    return refs if len(refs) <= 3 else []


def _record_ref(
    proj_dir: str, stem: str, ts: float, tab_dir: str, said: str, typed: str,
    home: Path, same_all: dict[Path, Path], born_all: dict[Path, float],
    same_allowed: dict[Path, Path], lost: collections.Counter,
) -> tuple[int, dict | None]:
    note_path = home / ".claude" / "projects" / proj_dir / "memory" / (stem + ".md")
    canon_all = same_all.get(note_path)
    if not canon_all or born_all.get(canon_all, 9e18) >= ts - 60:
        return 0, None
    if len(said + " " + typed[:600]) <= MIN_QUERY_CHARS:
        return 0, None
    canon_ok = same_allowed.get(note_path)
    if not canon_ok:
        lost[proj_dir] += 1
        return 1, None
    tab_proj = notes.tab_project(tab_dir)
    if not tab_proj:
        lost[tab_dir] += 1
        return 1, None
    return 1, {"t": ts, "tab_dir": tab_dir, "tab_proj": tab_proj, "canon": canon_ok, "said": said, "typed": typed}


def _process_blocks(
    content: list, ts: float, since: float, said: str, typed: str, tab_dir: str,
    got: set[tuple[str, str]], home: Path, same_all: dict[Path, Path],
    born_all: dict[Path, float], same_allowed: dict[Path, Path], lost: collections.Counter,
) -> tuple[str, int, list[dict]]:
    valid_n, kept = 0, []
    for block in content:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "text":
            said = str(block.get("text") or "")
        elif block.get("type") == "tool_use" and ts > since:
            for proj_dir, stem in _tool_refs(block):
                if stem == "MEMORY" or (proj_dir, stem) in got:
                    continue
                got.add((proj_dir, stem))
                v, item = _record_ref(proj_dir, stem, ts, tab_dir, said, typed, home, same_all, born_all, same_allowed, lost)
                valid_n += v
                if item:
                    kept.append(item)
    return said, valid_n, kept


def _scan_transcript(
    path: Path, since: float, home: Path, same_all: dict[Path, Path],
    born_all: dict[Path, float], same_allowed: dict[Path, Path], lost: collections.Counter,
) -> tuple[int, list[dict]]:
    try:
        raw = path.read_bytes()
    except OSError:
        return 0, []
    if b"/memory/" not in raw or b'"entrypoint":"sdk' in raw[:3000]:
        return 0, []
    said, typed, got, valid_n, kept = "", "", set(), 0, []
    for line in raw.split(b"\n"):
        if b'"text"' not in line and b"/memory/" not in line and b'"human"' not in line:
            continue
        rec = sj.load_dict(line)
        if not rec or rec.get("isSidechain"):
            continue
        content = (rec.get("message") or {}).get("content")
        if rec.get("type") == "user" and (rec.get("origin") or {}).get("kind") == "human":
            typed = _extract_typed(content)
            continue
        if rec.get("type") != "assistant" or not isinstance(content, list):
            continue
        ts = _epoch(str(rec.get("timestamp") or ""))
        if ts is None:
            continue
        said, v, more = _process_blocks(content, ts, since, said, typed, path.parent.name, got, home, same_all, born_all, same_allowed, lost)
        valid_n += v
        kept.extend(more)
    return valid_n, kept


def collect_cases(days: float = DEFAULT_DAYS, home: Path | None = None, now: float | None = None) -> dict:
    """Collect historical cases in memory only. Returns corpus, time-split cases, and loss counts."""
    root = Path(home or Path.home()).resolve()
    corpus = notes.load_corpus(root)
    same_all, born_all = _all_note_birth(root)
    since = (time.time() if now is None else float(now)) - days * 86400.0
    lost: collections.Counter = collections.Counter()
    total_valid, allowed_cases = 0, []
    projects_dir = root / ".claude" / "projects"
    if projects_dir.is_dir():
        for proj_dir in projects_dir.iterdir():
            if not proj_dir.is_dir():
                continue
            for jsonl in proj_dir.glob("*.jsonl"):
                try:
                    if jsonl.stat().st_mtime < since:
                        continue
                except OSError:
                    continue
                v, kept = _scan_transcript(jsonl, since, root, same_all, born_all, corpus["same"], lost)
                total_valid += v
                allowed_cases.extend(kept)
    allowed_cases.sort(key=lambda c: c["t"])
    mid = len(allowed_cases) // 2
    return {
        "corpus": corpus,
        "total_valid": total_valid,
        "lost": dict(lost),
        "lost_total": sum(lost.values()),
        "older": allowed_cases[:mid],
        "newer": allowed_cases[mid:],
    }


def _round_robin_paths(lists: list[list[Path]], k: int = 5) -> list[Path]:
    out: list[Path] = []
    seen: set[Path] = set()
    pos = [0] * len(lists)
    while len(out) < k:
        progressed = False
        for i, items in enumerate(lists):
            while pos[i] < len(items) and items[pos[i]] in seen:
                pos[i] += 1
            if pos[i] < len(items):
                path = items[pos[i]]
                pos[i] += 1
                seen.add(path)
                out.append(path)
                progressed = True
                if len(out) >= k:
                    break
        if not progressed:
            break
    return out


def _score_triples(cases: list[dict], rankings: dict[int, list[Path]]) -> tuple[int, int]:
    """Return (single_event_hits@5, three_event_run_hits@5) on `cases`."""
    hit1_ev, hit3_ev = 0, 0
    for i, case in enumerate(cases):
        if case["canon"] in rankings[i][:5]:
            hit1_ev += 1
        others = [(j, other) for j, other in enumerate(cases) if j != i]
        nearest = sorted(others, key=lambda pair: abs(pair[1]["t"] - case["t"]))[:2]
        triple = sorted([(i, case), *nearest], key=lambda pair: pair[1]["t"])
        if case["canon"] in _round_robin_paths([rankings[j] for j, _ in triple], k=5):
            hit3_ev += 1
    return hit1_ev, hit3_ev


def eval_words(corpus: dict, cases: list[dict]) -> dict:
    """Evaluate method (a): BM25 word search tuned on the older half."""
    t0 = time.time()
    rankings: dict[int, list[Path]] = {}
    for i, case in enumerate(cases):
        query = case["said"][-1800:] + " " + case["typed"][:1200]
        scored = notes.score_notes(corpus, case["tab_dir"], query, case["t"] - 60.0, strict_before=True)
        rankings[i] = [doc["path"] for _, doc in scored]
    elapsed = time.time() - t0
    hit1, hit3 = _score_triples(cases, rankings)
    return {
        "name": "(a) words (BM25 + index/proj boost)",
        "n": len(cases),
        "hit_1ev": hit1,
        "hit_3ev": hit3,
        "run_s": (elapsed / (len(cases) or 1)) * 3.0,
        "run_usd": 0.0,
        "total_usd": 0.0,
        "errors": 0,
    }


def ask_small_model(prompt: str, model: str = notes.MODEL) -> tuple[list[int], float, float, str]:
    """Call Claude headless with the exact options of coordinator.claude(), using `model` and PICK_SCHEMA."""
    program = shutil.which("claude") or str(Path.home() / ".local" / "bin" / "claude")
    env = {
        k: v for k, v in os.environ.items()
        if not k.startswith("CLAUDE_CODE_") and k not in ("CLAUDECODE", "CLAUDE_PROJECT_DIR")
    } | {"DISABLE_PROMPT_CACHING": "1"}
    command = [
        program, "-p", "--model", model, "--output-format", "json",
        "--json-schema", json.dumps(PICK_SCHEMA), "--tools", "",
        "--no-session-persistence", "--strict-mcp-config", "--setting-sources", "",
        "--system-prompt", SYSTEM_PROMPT,
    ]
    t0 = time.time()
    try:
        proc = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=env, cwd=tempfile.gettempdir(), start_new_session=True,
        )
    except OSError as exc:
        return [], time.time() - t0, 0.0, "start failed: %s" % exc
    try:
        out, _ = proc.communicate(prompt.encode("utf-8", "replace"), timeout=MODEL_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.communicate()
        return [], time.time() - t0, 0.0, "timeout"
    dt = time.time() - t0
    said = sj.load_dict(out) or {}
    usd = float(said["total_cost_usd"]) if isinstance(said.get("total_cost_usd"), (int, float)) else 0.0
    answer = said.get("structured_output")
    if proc.returncode != 0 or said.get("is_error") or not isinstance(answer, dict):
        return [], dt, usd, "exit=%d" % proc.returncode
    picks = answer.get("picks")
    return ([p for p in picks if isinstance(p, int)], dt, usd, "") if isinstance(picks, list) else ([], dt, usd, "missing picks")


def _candidates_for_case(corpus: dict, case: dict) -> tuple[list[tuple[Path, str]], str]:
    tp = case["tab_proj"]
    qtext = case["said"][-1200:] + " " + case["typed"][:1200]
    qs = set(notes.tokens(qtext))
    scored = notes.score_notes(corpus, case["tab_dir"], qtext, case["t"] - 60.0, same_boost=15.0, idx_boost=15.0, strict_before=True)
    score_map = {doc["path"]: sc for sc, doc in scored}
    pool = {doc["path"] for _, doc in scored[:30]}
    idx_projs = ([tp] if tp else []) + (["your-private-harness"] if tp == "model-eval" else [])
    by_canon = corpus["by_canon"]
    for proj in idx_projs:
        for path, _ in corpus["index_lines"].get(proj, []):
            if by_canon[path]["mtime"] < case["t"] - 60.0:
                pool.add(path)
    cands = []
    for path in sorted(pool, key=lambda p: -score_map.get(p, 0.0)):
        doc = by_canon[path]
        label = doc["index_line"][:160] if doc["index_line"] else "%s: %s" % (doc["file_stem"], doc["desc"][:140])
        snip = notes.best_sentence(doc["body"], qs)[:90]
        cands.append((path, "[%s] %s" % (doc["project"], label) + (" | %s" % snip if snip and snip not in label else "")))
    prompt = "Tab project: %s\nHuman's last message:\n%s\n\nTab's latest message:\n%s\n\nCandidate notes:\n%s" % (
        tp or "unknown", case["typed"][:1200] or "(none)", case["said"][-1200:] or "(none)",
        "\n".join("%d. %s" % (i, lbl) for i, (_, lbl) in enumerate(cands)),
    )
    return cands, prompt


def eval_small_model(
    corpus: dict, cases: list[dict], *, max_usd: float = DEFAULT_MAX_USD,
    workers: int = 4, ask=ask_small_model, progress: bool = False,
) -> dict:
    """Evaluate method (b): small model picking from project index + top-30 word hits."""
    prepped = [(i, case, *_candidates_for_case(corpus, case)) for i, case in enumerate(cases)]
    in_pool = sum(1 for _, case, cands, _ in prepped if any(p == case["canon"] for p, _ in cands))
    rankings: dict[int, list[Path]] = {i: [] for i in range(len(cases))}
    times, budget_lock, spent, errors, stopped = [], threading.Lock(), [0.0], [0], [False]

    def run_one(item):
        i, _, cands, prompt = item
        with budget_lock:
            if spent[0] >= max_usd - 0.02:
                stopped[0] = True
                return i, [], 0.0, 0.0, "budget_cap"
        picks, dt, usd, err = ask(prompt)
        with budget_lock:
            spent[0] += usd
            errors[0] += bool(err)
        chosen = list(dict.fromkeys(cands[idx][0] for idx in picks if 0 <= idx < len(cands)))[:5]
        return i, chosen, dt, usd, err

    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for fut in concurrent.futures.as_completed([pool.submit(run_one, item) for item in prepped]):
            i, chosen, dt, usd, err = fut.result()
            rankings[i] = chosen
            if dt > 0:
                times.append(dt)
            if progress:
                print("  [model] case %2d/%d hit=%-5s time=%.1fs cost=$%.4f err=%s" % (i + 1, len(cases), cases[i]["canon"] in chosen[:5], dt, usd, err or "-"), flush=True)

    hit1, hit3 = _score_triples(cases, rankings)
    n = len(cases) or 1
    times_sorted = sorted(times) or [0.0]
    p80_t = times_sorted[min(len(times_sorted) - 1, int(0.8 * len(times_sorted)))]
    return {
        "name": "(b) small model (%s)" % notes.MODEL,
        "n": len(cases),
        "hit_1ev": hit1,
        "hit_3ev": hit3,
        "pool_hits": in_pool,
        "run_s": p80_t,
        "med_call_s": times_sorted[len(times_sorted) // 2],
        "max_call_s": times_sorted[-1],
        "run_usd": 3.0 * spent[0] / n,
        "total_usd": spent[0],
        "errors": errors[0],
        "budget_stopped": stopped[0],
    }


def passes_bar(row: dict) -> bool:
    """True iff 3-event hit rate >= 50%, run time < 10 s, and run cost < $0.02."""
    return row["hit_3ev"] / (row["n"] or 1) >= BAR_HIT_RATE and row["run_s"] < BAR_MAX_SECONDS and row["run_usd"] < BAR_MAX_USD


def _fmt_utc(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def format_table(data: dict, rows: list[dict], split_name: str = "newer") -> str:
    """Render the single summary table with no tab or note text."""
    older, newer = data["older"], data["newer"]
    lines = [
        "Note search measurement (split=%s; private/tab/note text omitted)" % split_name,
        "Allowed projects (%d): %s" % (len(notes.ALLOWED_PROJECTS), ", ".join(sorted(notes.ALLOWED_PROJECTS))),
        "Allowed unique notes: %d | Total valid cases: %d | Lost to allowlist: %d"
        % (len(data["corpus"]["docs"]), data["total_valid"], data["lost_total"]),
    ]
    if data["lost"]:
        lines.append("Lost cases by excluded project dir: %s" % ", ".join("%s=%d" % kv for kv in sorted(data["lost"].items())))
    if older:
        lines.append("Older half (tuning): %d cases (%s .. %s)" % (len(older), _fmt_utc(older[0]["t"]), _fmt_utc(older[-1]["t"])))
    if newer:
        lines.append("Newer half (report): %d cases (%s .. %s)" % (len(newer), _fmt_utc(newer[0]["t"]), _fmt_utc(newer[-1]["t"])))
    header = "%-38s | %5s | %11s | %11s | %8s | %8s | %5s" % ("Method", "Cases", "1-ev top-5", "3-ev top-5", "Time/run", "Cost/run", "Bar")
    lines.extend(["", header, "-" * len(header)])
    for row in rows:
        n = row["n"] or 1
        lines.append(
            "%-38s | %5d | %2d/%-2d (%4.1f%%) | %2d/%-2d (%4.1f%%) | %6.2fs | $%6.4f | %5s"
            % (row["name"][:38], row["n"], row["hit_1ev"], row["n"], 100.0 * row["hit_1ev"] / n,
               row["hit_3ev"], row["n"], 100.0 * row["hit_3ev"] / n, row["run_s"], row["run_usd"], "PASS" if passes_bar(row) else "FAIL")
        )
    lines.extend([
        "",
        "Bar: 3-event top-5 >= 50.0%, time < 10.0s, cost < $0.0200",
        "Total model spend: $%.4f (limit $%.2f)" % (sum(r.get("total_usd", 0.0) for r in rows), DEFAULT_MAX_USD),
        "Switch: ON = %s" % ("True" if any(passes_bar(r) for r in rows) else "False"),
    ])
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Measure note search methods on historical cases (no private text).")
    parser.add_argument("--days", type=float, default=DEFAULT_DAYS)
    parser.add_argument("--split", choices=("older", "newer"), default="newer")
    parser.add_argument("--no-model", action="store_true")
    parser.add_argument("--max-usd", type=float, default=DEFAULT_MAX_USD)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--progress", action="store_true")
    parser.add_argument("--home", type=Path, default=None)
    args = parser.parse_args(argv)
    data = collect_cases(days=args.days, home=args.home)
    target = data[args.split]
    rows = [eval_words(data["corpus"], target)]
    if not args.no_model:
        rows.append(eval_small_model(data["corpus"], target, max_usd=args.max_usd, workers=args.workers, progress=args.progress))
    print(format_table(data, rows, split_name=args.split))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
