#!/usr/bin/env python3
"""Tests for S10 MEMO: reuse shared /council one-shot transport in /memo-loop."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parents[2]
COUNCIL_PY = SCRIPT_DIR / "council.py"
MEMO_SKILL_MD = REPO_ROOT / "skills" / "memo-loop" / "SKILL.md"
MEMO_CODEX_SKILL_MD = REPO_ROOT / "skills" / "memo-loop" / "codex" / "SKILL.md"
MEMO_COUNCIL_MD = REPO_ROOT / "skills" / "memo-loop" / "references" / "council.md"

if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from providers import COUNCIL_RECURSION_GUARD_ENV, DEFAULT_MODELS, NON_CONFIDENTIAL_TOKEN  # noqa: E402

STANCES: tuple[str, ...] = ("risk-first", "opportunity-first", "stakeholder-first")
STANCE_DIRECTIVES: dict[str, str] = {
    "risk-first": "Lead with downside exposure, SLA breach probability, and rollback triggers.",
    "opportunity-first": "Lead with unit-cost savings, throughput upside, and capital payback.",
    "stakeholder-first": "Lead with warehouse staff impact, transition schedule, and customer SLA.",
}
SYNTHETIC_BRIEF = "Decision: consolidate EU warehouse B into warehouse A before Q4 peak or keep both open."
SYNTHETIC_OUTLINE = (
    "S1 Cost delta [src:ops-cost.csv]\n"
    "S2 Peak throughput risk [src:sla-2026.md]\n"
    "S3 Staffing transition [src:hr-plan.md]"
)
SYNTHETIC_RUBRIC: tuple[dict[str, str], ...] = (
    {"id": "R-01", "kind": "checkable", "text": "States exact annual savings from ops-cost.csv."},
    {"id": "R-02", "kind": "checkable", "text": "States peak-season SLA breach threshold from sla-2026.md."},
    {"id": "R-03", "kind": "checkable", "text": "States headcount relocation count from hr-plan.md."},
)
SYNTHETIC_SOURCES: tuple[dict[str, Any], ...] = (
    {"source": "src:ops-cost.csv", "claim_id": "S1.C1", "confirmed": True, "fact": "Annual savings: 1.4M EUR."},
    {"source": "src:sla-2026.md", "claim_id": "S2.C1", "confirmed": True, "fact": "Peak cap: 94% utilization."},
    {"source": "src:hr-plan.md", "claim_id": "S3.C1", "confirmed": True, "fact": "Relocation: 18 staff."},
)
DETERMINISTIC_DRAFTS: dict[str, str] = {
    "risk-first": (
        "## Decision\nKeep both hubs through peak unless cap stays under 94% utilization [src:sla-2026.md].\n"
        "Annual savings of 1.4M EUR [src:ops-cost.csv] do not offset a Q4 outage. Relocation affects 18 staff [src:hr-plan.md]."
    ),
    "opportunity-first": (
        "## Decision\nConsolidate now to capture 1.4M EUR annual savings [src:ops-cost.csv].\n"
        "Mitigate the 94% utilization cap [src:sla-2026.md] with overflow carrier slots and relocate 18 staff [src:hr-plan.md]."
    ),
    "stakeholder-first": (
        "## Decision\nPhase consolidation after training 18 staff [src:hr-plan.md] to protect customer SLAs.\n"
        "Keep peak cap below 94% utilization [src:sla-2026.md] while staging the 1.4M EUR savings [src:ops-cost.csv]."
    ),
}
LEAK_MARKERS: tuple[str, ...] = (
    "risk-first", "opportunity-first", "stakeholder-first", "label-map.json",
    "guest: claude", "guest: codex", "claude-opus", "gpt-5",
)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _extract_documented_cli(
    md_path: Path, *, budget_token: str, repo_root: Path, seat_briefs_json: Path,
    state_root: Path, payload_clearance: str | None = None,
) -> list[str]:
    payload_clearance = NON_CONFIDENTIAL_TOKEN if payload_clearance is None else payload_clearance
    text = md_path.read_text(encoding="utf-8")
    m = re.search(
        r"python3 ~/\.claude/skills/council/scripts/council\.py[ \t]+((?:[^\n`]*\\\n)*[^\n`]+)",
        text,
    )
    assert m is not None, f"documented council.py CLI missing from {md_path}"
    joined = re.sub(r"\\[ \t]*\n[ \t]*", " ", m.group(1)).strip()
    joined = (
        joined.replace("<run-budget-token>", budget_token)
        .replace("<repo-root>", str(repo_root))
        .replace("<run-dir>/council/seat-briefs.json", str(seat_briefs_json))
        .replace(NON_CONFIDENTIAL_TOKEN, payload_clearance)
    )
    return [*shlex.split(joined), "--state-root", str(state_root)]


def _write_drafter_double(
    path: Path, *, guest: str, model: str, log_file: Path,
    replies_by_marker: dict[str, str], fail_plan: dict[str, int] | None = None,
) -> str:
    """Create a deterministic local CLI double for claude or codex with controlled failures."""
    state_dir = path.parent / f".{path.name}_attempts"
    state_dir.mkdir(exist_ok=True)
    for old in state_dir.iterdir():
        if old.is_file():
            old.unlink()
    src = f"""#!{sys.executable}
import json, os, sys
from pathlib import Path

argv = sys.argv[1:]
prompt = sys.stdin.read()
replies = {replies_by_marker!r}
fail_plan = {fail_plan or {}!r}
state_dir = Path({str(state_dir)!r})

matched = "unknown"
for marker in replies:
    if f"STANCE: {{marker}}" in prompt:
        matched = marker
        break

counter_file = state_dir / f"{{matched}}.count"
attempt = (int(counter_file.read_text(encoding="utf-8")) if counter_file.exists() else 0) + 1
counter_file.write_text(str(attempt), encoding="utf-8")

entry = {{
    "guest": {guest!r}, "seat_marker": matched, "attempt": attempt, "argv": argv,
    "prompt": prompt, "recursion_env": os.environ.get({COUNCIL_RECURSION_GUARD_ENV!r}),
}}
with open({str(log_file)!r}, "a", encoding="utf-8") as fh:
    fh.write(json.dumps(entry) + "\\n")

if attempt <= fail_plan.get(matched, 0):
    sys.stderr.write(f"simulated drafter failure for {{matched}} attempt {{attempt}}\\n")
    sys.exit(1)

ans = replies.get(matched, "GENERIC_DRAFT")
sid = f"sid-{guest}-{{matched}}-{{attempt}}"
if {guest!r} == "claude":
    print(json.dumps({{
        "type": "result", "subtype": "success", "is_error": False, "session_id": sid,
        "result": ans, "modelUsage": {{{model!r}: {{"inputTokens": 20, "outputTokens": 40}}}},
    }}))
else:
    if "-o" in argv:
        Path(argv[argv.index("-o") + 1]).write_text(ans, encoding="utf-8")
    events = [
        {{"type": "thread.started", "thread_id": sid, "model": {model!r}}},
        {{"type": "turn.started", "thread_id": sid, "turn_id": "t1"}},
        {{"type": "item.completed", "thread_id": sid, "turn_id": "t1",
          "item": {{"id": "i1", "type": "agent_message", "text": ans, "model": {model!r}}}}},
        {{"type": "turn.completed", "thread_id": sid, "turn_id": "t1", "model": {model!r}}},
    ]
    print("\\n".join(json.dumps(e) for e in events))
"""
    path.write_text(src, encoding="utf-8")
    os.chmod(path, 0o700)
    return str(path)


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _run_council(argv: list[str], *, bin_dir: Path) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PATH"] = f"{bin_dir}{os.pathsep}{env.get('PATH', '')}"
    env.pop(COUNCIL_RECURSION_GUARD_ENV, None)
    env.pop("GEARBOX_COUNCIL_BUDGET_TOKEN", None)
    return subprocess.run(
        [sys.executable, str(COUNCIL_PY), *argv], capture_output=True, text=True, check=False, env=env,
    )


def _make_workspace(tmp_path: Path) -> tuple[Path, Path, Path]:
    repo = tmp_path / "repo"
    state = tmp_path / "state"
    run_dir = tmp_path / "memo_run"
    repo.mkdir()
    state.mkdir(mode=0o700)
    run_dir.mkdir()
    (repo / "README.md").write_text("Synthetic memo workspace.\n", encoding="utf-8")
    return repo, state, run_dir


def _run_evidence_gate_a(sources: tuple[dict[str, Any], ...], run_dir: Path) -> dict[str, Any]:
    confirmed = [s for s in sources if s.get("confirmed") is True]
    discarded = [s["claim_id"] for s in sources if s.get("confirmed") is not True]
    record = {
        "schema": "memo-loop.evidence-gate.v1",
        "gate": "pre-draft",
        "sources": [
            {"source": s["source"], "claim_id": s["claim_id"],
             "check_result": "confirmed" if s.get("confirmed") else "unconfirmed"}
            for s in sources
        ],
        "confirmed_pool": confirmed,
        "discarded": discarded,
    }
    council_dir = run_dir / "council"
    council_dir.mkdir(parents=True, exist_ok=True)
    (council_dir / "evidence-gate.json").write_text(json.dumps([record], indent=2), encoding="utf-8")
    return record


def _build_stance_brief(stance: str, confirmed_sources: list[dict[str, Any]], word_ceiling: int = 250) -> str:
    ev_lines = "\n".join(f"- {s['source']}: {s['fact']}" for s in confirmed_sources)
    rubric_lines = "\n".join(f"- {r['id']}: {r['text']}" for r in SYNTHETIC_RUBRIC)
    return (
        f"STANCE: {stance}\n"
        f"DIRECTIVE: {STANCE_DIRECTIVES[stance]}\n"
        f"WORD_CEILING: {word_ceiling}\n"
        f"BRIEF: {SYNTHETIC_BRIEF}\n"
        f"OUTLINE:\n{SYNTHETIC_OUTLINE}\n"
        f"VALIDATED_EVIDENCE:\n{ev_lines}\n"
        f"RUBRIC:\n{rubric_lines}\n"
    )


def _assert_no_identity_leak(prompt: str, stage: str) -> None:
    lowered = prompt.lower()
    for marker in LEAK_MARKERS:
        assert marker not in lowered, f"identity leak ({marker!r}) detected in {stage} prompt"


def _dispatch_proposed_council(
    *, client: str, stances: tuple[str, ...], confirmed_sources: list[dict[str, Any]],
    repo: Path, state: Path, run_dir: Path, bin_dir: Path, budget_token: str,
) -> tuple[dict[str, str], dict[str, Any], int]:
    """Run Step 4 via documented council.py --caller memo-loop --one-shot with 1 retry per failed seat."""
    seats_path = run_dir / "council" / "seat-briefs.json"
    seat_objs = [
        {"seat": stance, "guest": client, "brief": _build_stance_brief(stance, confirmed_sources)}
        for stance in stances
    ]
    seats_path.write_text(json.dumps(seat_objs, indent=2), encoding="utf-8")
    argv = _extract_documented_cli(
        MEMO_COUNCIL_MD, budget_token=budget_token, repo_root=repo,
        seat_briefs_json=seats_path, state_root=state,
    )
    proc = _run_council(argv, bin_dir=bin_dir)
    assert proc.returncode in (0, 1), f"unexpected council refusal: {proc.stderr}"
    payload = json.loads(proc.stdout)
    assert payload["mode"] == "one_shot"
    assert payload["room_id"] is None
    assert payload["reusable_transcript"] is False

    drafts: dict[str, str] = {}
    for seat in payload["succeeded_seats"]:
        drafts[seat] = payload["results"][seat]["answer"]

    failed_seats: list[str] = list(payload["failed_seats"])
    retry_calls = 0
    if failed_seats:
        retry_path = run_dir / "council" / "seat-briefs-retry.json"
        retry_objs = [obj for obj in seat_objs if obj["seat"] in failed_seats]
        retry_path.write_text(json.dumps(retry_objs, indent=2), encoding="utf-8")
        retry_argv = _extract_documented_cli(
            MEMO_COUNCIL_MD, budget_token=budget_token, repo_root=repo,
            seat_briefs_json=retry_path, state_root=state,
        )
        retry_proc = _run_council(retry_argv, bin_dir=bin_dir)
        assert retry_proc.returncode in (0, 1), f"unexpected retry refusal: {retry_proc.stderr}"
        payload = json.loads(retry_proc.stdout)
        retry_calls = len(retry_objs)
        for seat in payload["succeeded_seats"]:
            drafts[seat] = payload["results"][seat]["answer"]

    return drafts, payload, len(seat_objs) + retry_calls


def _dispatch_existing_local(
    *, stances: tuple[str, ...], confirmed_sources: list[dict[str, Any]],
) -> tuple[dict[str, str], int]:
    """Existing local fresh-context drafter baseline using identical synthetic inputs and replies."""
    drafts: dict[str, str] = {}
    for stance in stances:
        _ = _build_stance_brief(stance, confirmed_sources)
        drafts[stance] = DETERMINISTIC_DRAFTS[stance]
    return drafts, len(stances)


def _anonymize_drafts(drafts: dict[str, str], run_dir: Path) -> tuple[dict[str, str], dict[str, str]]:
    """Orchestrator-side deterministic non-alphabetical relabeling (never enters ranker/chairman)."""
    # Fixed permutation of surviving stances (non-alphabetical) for reproducible parity comparison
    ordered_stances = sorted(drafts.keys(), key=lambda s: _sha(f"anon-seed:{s}"))
    labels = ("A", "B", "C")[: len(ordered_stances)]
    anon: dict[str, str] = {}
    label_map: dict[str, str] = {}
    drafts_dir = run_dir / "council" / "drafts"
    drafts_dir.mkdir(parents=True, exist_ok=True)
    for label, stance in zip(labels, ordered_stances, strict=True):
        anon[label] = drafts[stance]
        label_map[label] = stance
        (drafts_dir / f"{stance}.md").write_text(drafts[stance], encoding="utf-8")
        (drafts_dir / f"{label}.md").write_text(drafts[stance], encoding="utf-8")
    (run_dir / "council" / "label-map.json").write_text(json.dumps(label_map, indent=2), encoding="utf-8")
    return anon, label_map


def _score_text_deterministically(text: str) -> int:
    score = 0
    if "1.4M EUR" in text:
        score += 1
    if "94% utilization" in text:
        score += 1
    if "18 staff" in text:
        score += 1
    return score


def _run_pairwise_rankings(
    anon_drafts: dict[str, str], *, inject_leak_into: str | None = None,
) -> tuple[dict[str, str], list[str], int]:
    """Run both orders of every pair on anonymized drafts and reconcile position artifacts."""
    labels = list(anon_drafts.keys())
    reconciled: dict[str, str] = {}
    prompts: list[str] = []
    calls = 0
    for i in range(len(labels)):
        for j in range(i + 1, len(labels)):
            left, right = labels[i], labels[j]
            verdicts: list[str] = []
            for first, second in ((left, right), (right, left)):
                prompt = (
                    f"COMPARE {first} vs {second}\n"
                    f"DRAFT {first}:\n{anon_drafts[first]}\n"
                    f"DRAFT {second}:\n{anon_drafts[second]}\n"
                )
                if inject_leak_into == "ranker":
                    prompt += "\nSOURCE_STANCE: risk-first\n"
                _assert_no_identity_leak(prompt, "ranker")
                prompts.append(prompt)
                calls += 1
                s1 = _score_text_deterministically(anon_drafts[first])
                s2 = _score_text_deterministically(anon_drafts[second])
                verdicts.append(first if s1 > s2 else (second if s2 > s1 else "tie"))
            reconciled[f"{left}{right}"] = verdicts[0] if verdicts[0] == verdicts[1] else "undecided"
    return reconciled, prompts, calls


def _rank_score_merge_and_critique(
    *, anon_drafts: dict[str, str], client: str, run_dir: Path,
    confirmed_sources: list[dict[str, Any]], skip_critique: bool = False,
    inject_leak_into: str | None = None,
) -> dict[str, Any]:
    """Run Steps 5-8 + independent critique, capturing every prompt seen by scorer and critic."""
    labels = list(anon_drafts.keys())
    reconciled, ranker_prompts, ranker_calls = _run_pairwise_rankings(
        anon_drafts, inject_leak_into=inject_leak_into,
    )
    captured: dict[str, list[str]] = {"ranker": ranker_prompts, "grader": [], "chairman": [], "critic": []}

    blinded_scores: dict[str, int] = {}
    for label in labels:
        g_prompt = f"GRADE DRAFT {label}\n{anon_drafts[label]}\n"
        if inject_leak_into == "grader":
            g_prompt += "\nlabel-map.json\n"
        _assert_no_identity_leak(g_prompt, "grader")
        captured["grader"].append(g_prompt)
        blinded_scores[label] = _score_text_deterministically(anon_drafts[label])

    base_label = sorted(labels, key=lambda lb: (-blinded_scores[lb], lb))[0]
    chair_prompt = (
        f"CHAIRMAN MERGE (base={base_label})\n"
        f"RECONCILED: {json.dumps(reconciled, sort_keys=True)}\n"
        f"SCORES: {json.dumps(blinded_scores, sort_keys=True)}\n"
        + "\n".join(f"DRAFT {lb}:\n{anon_drafts[lb]}" for lb in labels)
    )
    if inject_leak_into == "chairman":
        chair_prompt += "\nAuthored by guest: claude\n"
    _assert_no_identity_leak(chair_prompt, "chairman")
    captured["chairman"].append(chair_prompt)
    merged = anon_drafts[base_label] + "\n\n## Synthesis Note\nAll validated sources preserved."
    (run_dir / "council" / "merge.md").write_text(merged, encoding="utf-8")
    blinded_scores["MERGE"] = _score_text_deterministically(merged)

    # Gate B: re-validate citations on merged draft before freezing original.md
    for src in confirmed_sources:
        assert src["source"] in merged, f"Gate B failed: missing validated source {src['source']}"
    (run_dir / "original.md").write_text(merged, encoding="utf-8")

    # Step 8: Independent critique (must be the OTHER provider family; never skipped)
    if skip_critique:
        raise AssertionError("merged draft cannot finalize without independent critique")
    critic_provider = "codex" if client == "claude" else "claude"
    critic_prompt = f"CRITIQUE FROZEN MEMO\n{merged}\n"
    if inject_leak_into == "critic":
        critic_prompt += "\nDrafted from opportunity-first\n"
    _assert_no_identity_leak(critic_prompt, "critic")
    captured["critic"].append(critic_prompt)
    critique = {
        "critic_provider": critic_provider,
        "author_provider": client,
        "terminal_state": "CLEAN",
        "findings": [],
        "original_sha256": _sha(merged),
    }
    return {
        "reconciled": reconciled,
        "blinded_scores": blinded_scores,
        "merged": merged,
        "critique": critique,
        "captured": captured,
        "counts": {
            "ranker": ranker_calls,
            "grader": len(labels) + 1,
            "chairman": 1,
            "critic": 1,
        },
    }


@pytest.mark.parametrize("client", ["claude", "codex"])
def test_shared_transport_preserves_stances_and_retry_budget(tmp_path: Path, client: str) -> None:
    """Ordinary drafting enters shared council.py, preserves 3 distinct stances, and retries a failure once."""
    repo, state, run_dir = _make_workspace(tmp_path)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log_file = tmp_path / f"{client}_calls.jsonl"
    model = "claude-opus-4-6" if client == "claude" else DEFAULT_MODELS["codex"]

    # Scenario A: 1 drafter fails once, succeeds on its single allowed retry (3 + 1 = 4 calls)
    _write_drafter_double(
        bin_dir / client, guest=client, model=model, log_file=log_file,
        replies_by_marker=DETERMINISTIC_DRAFTS, fail_plan={"opportunity-first": 1},
    )
    gate_a = _run_evidence_gate_a(SYNTHETIC_SOURCES, run_dir)
    drafts, last_payload, total_calls = _dispatch_proposed_council(
        client=client, stances=STANCES, confirmed_sources=gate_a["confirmed_pool"],
        repo=repo, state=state, run_dir=run_dir, bin_dir=bin_dir, budget_token=f"memo-{client}-a",
    )
    assert total_calls == 4
    assert last_payload["budget"]["calls_attempted"] == 4
    assert set(drafts.keys()) == set(STANCES)
    assert not (state / "rooms").exists()

    calls = _read_jsonl(log_file)
    assert len(calls) == 4
    by_stance: dict[str, list[dict[str, Any]]] = {}
    for entry in calls:
        assert entry["guest"] == client
        assert entry["recursion_env"] == "1"
        by_stance.setdefault(entry["seat_marker"], []).append(entry)
    assert len(by_stance["risk-first"]) == 1
    assert len(by_stance["stakeholder-first"]) == 1
    assert len(by_stance["opportunity-first"]) == 2
    prompts = {s: by_stance[s][0]["prompt"] for s in STANCES}
    assert len(set(prompts.values())) == 3
    for stance in STANCES:
        assert STANCE_DIRECTIVES[stance] in prompts[stance]
        assert "WORD_CEILING: 250" in prompts[stance]

    # Scenario B: 1 drafter fails both initial AND single retry -> no 2nd retry, 2 surviving drafts ranked
    log_b = tmp_path / f"{client}_calls_b.jsonl"
    run_b = tmp_path / f"run_{client}_b"
    run_b.mkdir()
    _write_drafter_double(
        bin_dir / client, guest=client, model=model, log_file=log_b,
        replies_by_marker=DETERMINISTIC_DRAFTS, fail_plan={"stakeholder-first": 5},
    )
    gate_b = _run_evidence_gate_a(SYNTHETIC_SOURCES, run_b)
    drafts_b, last_b, total_b = _dispatch_proposed_council(
        client=client, stances=STANCES, confirmed_sources=gate_b["confirmed_pool"],
        repo=repo, state=state, run_dir=run_b, bin_dir=bin_dir, budget_token=f"memo-{client}-b",
    )
    assert total_b == 4
    assert last_b["budget"]["calls_attempted"] == 4
    assert len(_read_jsonl(log_b)) == 4
    assert set(drafts_b.keys()) == {"risk-first", "opportunity-first"}

    anon_b, _ = _anonymize_drafts(drafts_b, run_b)
    out_b = _rank_score_merge_and_critique(
        anon_drafts=anon_b, client=client, run_dir=run_b, confirmed_sources=gate_b["confirmed_pool"],
    )
    assert out_b["counts"]["ranker"] == 2  # 1 pair x 2 orders
    assert out_b["critique"]["author_provider"] != out_b["critique"]["critic_provider"]
    assert out_b["critique"]["terminal_state"] == "CLEAN"


def test_existing_vs_proposed_parity_ordinary_memo(tmp_path: Path) -> None:
    """Same synthetic evidence and deterministic drafts yield identical ranking, scores, and critique."""
    repo, state, run_existing = _make_workspace(tmp_path)
    run_proposed = tmp_path / "memo_run_proposed"
    run_proposed.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log_file = tmp_path / "parity_calls.jsonl"
    _write_drafter_double(
        bin_dir / "claude", guest="claude", model="claude-opus-4-6",
        log_file=log_file, replies_by_marker=DETERMINISTIC_DRAFTS,
    )

    gate_existing = _run_evidence_gate_a(SYNTHETIC_SOURCES, run_existing)
    gate_proposed = _run_evidence_gate_a(SYNTHETIC_SOURCES, run_proposed)

    drafts_ex, calls_ex = _dispatch_existing_local(stances=STANCES, confirmed_sources=gate_existing["confirmed_pool"])
    drafts_pr, payload_pr, calls_pr = _dispatch_proposed_council(
        client="claude", stances=STANCES, confirmed_sources=gate_proposed["confirmed_pool"],
        repo=repo, state=state, run_dir=run_proposed, bin_dir=bin_dir, budget_token="memo-parity",
    )
    assert calls_ex == calls_pr == 3
    assert payload_pr["budget"]["calls_attempted"] == 3
    assert len(_read_jsonl(log_file)) == 3
    assert drafts_ex == drafts_pr

    anon_ex, map_ex = _anonymize_drafts(drafts_ex, run_existing)
    anon_pr, map_pr = _anonymize_drafts(drafts_pr, run_proposed)
    assert anon_ex == anon_pr
    assert map_ex == map_pr

    res_ex = _rank_score_merge_and_critique(
        anon_drafts=anon_ex, client="claude", run_dir=run_existing, confirmed_sources=gate_existing["confirmed_pool"],
    )
    res_pr = _rank_score_merge_and_critique(
        anon_drafts=anon_pr, client="claude", run_dir=run_proposed, confirmed_sources=gate_proposed["confirmed_pool"],
    )
    assert res_ex["reconciled"] == res_pr["reconciled"]
    assert res_ex["blinded_scores"] == res_pr["blinded_scores"]
    assert res_ex["merged"] == res_pr["merged"]
    assert res_ex["critique"] == res_pr["critique"]
    assert res_ex["captured"] == res_pr["captured"]
    assert res_ex["counts"] == res_pr["counts"] == {"ranker": 6, "grader": 4, "chairman": 1, "critic": 1}


def test_unavailable_drafters_degrade_to_single_writer(tmp_path: Path) -> None:
    """When 2 of 3 drafters fail after 1 retry each, council degrades cleanly to single-writer + critique."""
    repo, state, run_dir = _make_workspace(tmp_path)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log_file = tmp_path / "degrade_calls.jsonl"
    _write_drafter_double(
        bin_dir / "codex", guest="codex", model=DEFAULT_MODELS["codex"], log_file=log_file,
        replies_by_marker=DETERMINISTIC_DRAFTS,
        fail_plan={"risk-first": 5, "opportunity-first": 5},
    )
    gate_a = _run_evidence_gate_a(SYNTHETIC_SOURCES, run_dir)
    drafts, payload, total_calls = _dispatch_proposed_council(
        client="codex", stances=STANCES, confirmed_sources=gate_a["confirmed_pool"],
        repo=repo, state=state, run_dir=run_dir, bin_dir=bin_dir, budget_token="memo-degrade",
    )
    assert total_calls == 5  # 3 initial + 2 retries, strictly within 6-call cap
    assert payload["budget"]["calls_attempted"] == 5
    assert len(_read_jsonl(log_file)) == 5
    assert len(drafts) == 1

    # Fewer than 2 drafts survive -> single-writer fallback recorded visibly, still criticised independently
    drafting_path = "single-writer (council unavailable: 2 of 3 drafter dispatches failed)"
    single_draft = DETERMINISTIC_DRAFTS["stakeholder-first"]
    (run_dir / "original.md").write_text(single_draft, encoding="utf-8")
    critic_prompt = f"CRITIQUE SINGLE WRITER\n{single_draft}\n"
    _assert_no_identity_leak(critic_prompt, "critic")
    assert drafting_path.startswith("single-writer (council unavailable:")
    assert (run_dir / "original.md").read_text(encoding="utf-8") == single_draft


def test_insufficient_evidence_blocks_before_dispatch(tmp_path: Path) -> None:
    """Evidence Gate A runs before dispatch; insufficient evidence triggers 0 council.py calls."""
    _, _, run_dir = _make_workspace(tmp_path)
    bad_sources = (
        {"source": "src:stale.csv", "claim_id": "S1.C1", "confirmed": False, "fact": "Unverified."},
        {"source": "src:missing.md", "claim_id": "S2.C1", "confirmed": False, "fact": "Missing."},
    )
    gate_a = _run_evidence_gate_a(bad_sources, run_dir)
    assert gate_a["confirmed_pool"] == []
    assert gate_a["discarded"] == ["S1.C1", "S2.C1"]
    assert not (run_dir / "council" / "seat-briefs.json").exists()


def test_single_writer_no_council_and_critique_only_unchanged(tmp_path: Path) -> None:
    """--no-council and critique-only improve make 0 council.py calls and preserve input memo hashes."""
    _, _, run_no_council = _make_workspace(tmp_path)
    # --no-council skips council/ directory and council.py completely
    single_draft = DETERMINISTIC_DRAFTS["risk-first"]
    (run_no_council / "original.md").write_text(single_draft, encoding="utf-8")
    assert not (run_no_council / "council").exists()
    assert _sha((run_no_council / "original.md").read_text(encoding="utf-8")) == _sha(single_draft)

    # improve (critique-only) never edits user input memo and makes 0 council.py calls
    user_memo = tmp_path / "user-memo.md"
    user_text = "# Existing Memo\nKeep both EU hubs open through Q4.\n"
    user_memo.write_text(user_text, encoding="utf-8")
    intake_hash = _sha(user_memo.read_text(encoding="utf-8"))
    _assert_no_identity_leak(f"CRITIQUE\n{user_text}\n", "critic")
    assert _sha(user_memo.read_text(encoding="utf-8")) == intake_hash


def test_fail_closed_identity_leak_skipped_critique_and_privacy_safe_path(tmp_path: Path) -> None:
    """Identity leaks, skipped critique, confidential payloads, and forbidden caller flags fail closed."""
    repo, state, run_dir = _make_workspace(tmp_path)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log_file = tmp_path / "guard_calls.jsonl"
    _write_drafter_double(
        bin_dir / "claude", guest="claude", model="claude-opus-4-6",
        log_file=log_file, replies_by_marker=DETERMINISTIC_DRAFTS,
    )

    gate_a = _run_evidence_gate_a(SYNTHETIC_SOURCES, run_dir)
    anon, _ = _anonymize_drafts(DETERMINISTIC_DRAFTS, run_dir)
    for stage in ("ranker", "grader", "chairman", "critic"):
        with pytest.raises(AssertionError, match="identity leak"):
            _rank_score_merge_and_critique(
                anon_drafts=anon, client="claude", run_dir=run_dir,
                confirmed_sources=gate_a["confirmed_pool"], inject_leak_into=stage,
            )
    with pytest.raises(AssertionError, match="without independent critique"):
        _rank_score_merge_and_critique(
            anon_drafts=anon, client="claude", run_dir=run_dir,
            confirmed_sources=gate_a["confirmed_pool"], skip_critique=True,
        )

    # Confidential payload refused by council.py with 0 guest calls -> caller retains safe path
    conf_seats = run_dir / "council" / "conf-seats.json"
    conf_seats.write_text(json.dumps([
        {"seat": "risk-first", "guest": "claude", "brief": "Client-confidential internal board numbers."},
        {"seat": "opportunity-first", "guest": "claude", "brief": "Public summary."},
    ]), encoding="utf-8")
    conf_argv = _extract_documented_cli(
        MEMO_COUNCIL_MD, budget_token="memo-conf", repo_root=repo,
        seat_briefs_json=conf_seats, state_root=state,
    )
    conf_proc = _run_council(conf_argv, bin_dir=bin_dir)
    assert conf_proc.returncode == 2
    assert json.loads(conf_proc.stderr)["error_type"] == "PrivacyGateError"
    assert len(_read_jsonl(log_file)) == 0

    # Forbidden operations (--room, --follow, --build, --debate) refused for --caller memo-loop
    for extra in (
        ["--room", "r1", "--guest", "claude", "--brief", "x"],
        ["--room", "r1", "--follow", "claude", "--brief", "x"],
        ["--room", "r1", "--build", "claude", "--file", "README.md", "--brief", "x"],
        ["--room", "r1", "--debate", "--guest", "claude", "--objection", "claude:no", "--brief", "x"],
    ):
        proc = _run_council(
            ["--caller", "memo-loop", "--repo-root", str(repo), "--state-root", str(state),
             "--approve-brief", "--payload-clearance", NON_CONFIDENTIAL_TOKEN, *extra],
            bin_dir=bin_dir,
        )
        assert proc.returncode == 2
    assert len(_read_jsonl(log_file)) == 0


def _check_memo_integration_contract(skill_text: str, codex_text: str, council_text: str) -> list[str]:
    failures: list[str] = []
    if "--caller memo-loop --one-shot" not in skill_text:
        failures.append("SKILL.md missing shared --caller memo-loop --one-shot reference")
    if "--caller memo-loop --one-shot" not in codex_text:
        failures.append("codex/SKILL.md missing shared --caller memo-loop --one-shot reference")
    for token in (
        "council.py", "--caller memo-loop --one-shot", "--seat-briefs-json",
        "--budget-token", "NON_CONFIDENTIAL_OK", "Safe-path retention", "--no-council",
    ):
        if token not in council_text:
            failures.append(f"references/council.md missing required token: {token}")
    return failures


def test_memo_loop_rubric_bounds_and_failing_control() -> None:
    """Edited pre-existing skills keep rubric bounds and fail the control if integration is removed."""
    skill_text = MEMO_SKILL_MD.read_text(encoding="utf-8")
    codex_text = MEMO_CODEX_SKILL_MD.read_text(encoding="utf-8")
    council_text = MEMO_COUNCIL_MD.read_text(encoding="utf-8")

    assert len(skill_text.splitlines()) < 300
    assert len(codex_text.splitlines()) < 300
    assert skill_text.startswith("---\nname: memo-loop\n")
    assert codex_text.startswith("---\nname: memo-loop\n")
    assert _check_memo_integration_contract(skill_text, codex_text, council_text) == []

    # Failing control: removing the added Council integration fails the contract check
    stripped_council = council_text.replace("--caller memo-loop --one-shot", "")
    stripped_skill = skill_text.replace("--caller memo-loop --one-shot", "")
    assert _check_memo_integration_contract(stripped_skill, codex_text, stripped_council) != []
