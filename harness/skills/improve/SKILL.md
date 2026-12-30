---
name: improve
description: Review the current conversation and recent session history to suggest improvements to the project's configuration — AGENTS.md, CLAUDE.md, skills, frameworks, memory, agents (NOT source code architecture; for that use improve-codebase-architecture). Use when the user runs /improve or asks for a retrospective, harness improvement sweep, or relevance audit of existing rules, memories, or skills. Covers the selected scope with extra weight on requested areas. Works on any repo structure.
---

# Retrospective

Review the selected scope, cross-reference against config files, and present suggestions as one short numbered list in plain words, with one question for the set. The technical detail goes to a details file.

**Checklist (8 top-level phases):**
0. [ ] Mode check — automatic focused closeout, audit mode, or default sweep (see Modes)
1. [ ] Load Learnings
2. [ ] Scope Selection
3. [ ] Phase 1 & 2 — Discovery + History Scan (background, parallel)
4. [ ] Phase 3 — Current Conversation Analysis
5. [ ] Phase 4 — Cross-Reference & Categorize
6. [ ] Phase 5 — Present Findings
7. [ ] Phase 6 — Apply Changes
8. [ ] Save Learnings

**Announce:** "Starting retrospective..."

**Arguments = targeted feedback.** Give feedback priority within the selected scope. Works mid-conversation or end-of-session.

## Modes — check before anything else

**Automatic focused closeout (current-task scope) — check BEFORE Load Learnings, Scope Selection, or any historical check (including `~/.gearbox-state/improve/standing-default-classes.json`):** triggered automatically when substantive work ends or a correction changes course (from `CLAUDE.md` / `codex/global-instructions.md`, with or without a hook). Every caller-invoked or automated `/improve` entry point MUST pass explicit current-task scope (`Current conversation only`) so automated paths produce zero `improve-scope` prompts, while explicit manual `/improve` follows the scope that the user names, else the current conversation.
`Read ~/.claude/references/improve/targeted.md` and follow it INSTEAD of Load Learnings, Scope Selection, Phases 1–6, and Save Learnings.
Automatic mode reuses the evaluator JSON passed by the caller if `improve_focus.py` already ran for this `(task_id, revision)` (do not re-run `improve_focus.py`), or runs `python3 ~/.claude/scripts/improve_focus.py` once when no result exists yet, honors the `observation_only` default stage until operator-authorized activation (`scripts/improve_evidence.py activate`), respects kill switches (`IMPROVE_NUDGE=off` / `~/.gearbox-state/improve/DISABLED`), ignores legacy closeout notices for that task, reads only the current result, trusted policy, and matching private local observations, bypasses full-scan, vault aliases, personal memory, approval, history, shared ledger, learnings writers, and `~/.gearbox-state/improve/last-full-scope`, starts no child agent or additional model, prefers an in-scope correction to current work, and stays quiet on clean close.

**Default (explicit manual `/improve`):** the retrospective below. It hunts for what is MISSING. `/improve full` is the full scan; without it the run covers the current conversation. At explicit Claude `/improve` entry (unless `IMPROVE_NUDGE=off` or `~/.gearbox-state/improve/DISABLED` is set; skip when invoked via Codex `$improve-harness`, which records `codex` itself), record the manual start separately without invoking `improve_focus.py`, starting a focused review, or changing scope selection:
`python3 -c "import os, sys; from pathlib import Path; sys.path.insert(0, str(Path.home()/'.claude/scripts')); import improve_evidence as ie; ie.record_rollout_event(ie.PrivateEvidenceStore(Path(os.environ.get('IMPROVE_EVIDENCE_STORE') or ie.DEFAULT_STORE_ROOT)), 'claude', event_kind='manual_start')"`

**`/improve audit` — relevance audit.** Scores what ALREADY exists (every memory,
every CLAUDE.md rule, every skill description) against recent transcripts, and is the
only path that proposes deletions and demotions. Also triggered without the argument
when the user asks to re-validate, re-score, prune or spring-clean existing rules,
memories or skills — "are these rules still true?", "what can we delete?", "which of
these ever fire?".
`Read ~/.claude/references/improve/relevance-audit.md` and follow it INSTEAD
of Phases 1–5. Load Learnings, the Phase 5 evidence gates, **Phase 6 Apply Changes**
and Save Learnings still apply — an accepted deletion or demotion is applied through
Phase 6 like any other accepted finding, and produces the same Changes Applied summary.
Its recipes are in `apply-changes.md`; the audit-only carve-outs are in the audit
file's Step 6.

## Load Learnings

Before scope selection, read `~/.claude/improve-learnings.md` if it exists. This file tracks patterns from prior runs: acceptance rates by category, modify signals, user preferences.

- **Deprioritize** finding types consistently rejected across runs, **Boost** categories consistently accepted. Count only individually answered findings; a batch answer ('Apply all' / 'Apply none') is not evidence about one category.
- **Adapt** rule-writing style based on modify signals (e.g., if user repeatedly softens NEVER to Avoid, propose softer language for non-critical rules)
- If file doesn't exist, proceed normally — it will be created at the end of this run

**Also read the evidence ledger `~/.claude/improve-ledger.json`** — it carries gap
sightings and past rejections across runs, and Phase 5's three evidence gates cannot
run without it. Apply the 90-day expiry on read, and treat a missing, unparseable or
wrong-shaped file as an empty ledger and SAY SO in the run summary.
`Read ~/.claude/references/improve/evidence-ledger.md` for the schema, the
lifecycle rules and the failure handling — that file is the contract.

## Scope Selection

Use the scope set by the user or calling skill. If both specify a scope, follow the user.
If neither sets the scope, NEVER ask: use **Current conversation only** and print this line. Why: all 43 saved reports of 2026-12-24 to 2026-12-28 had this scope, so the question only cost the owner an answer (owner).

`Scope: this conversation. Last full scan: <date>. For a full scan, type /improve full.` The date is `date -r ~/.gearbox-state/improve/last-full-scope +%F`, or "never" when that file is missing.

**The two scopes:**
- **Historical + current conversation** (`/improve full`) — Full scan: history from recent sessions, prior /improve audit, plus current conversation analysis
- **Current conversation only** (default) — Analyze only this session's patterns and feedback (the one exception: the 'Standing default' check below reads the local question counter, which counts past questions; it adds no history analysis)

Store the selected `scope` for the rest of the skill.

## Phase 1 & 2: Discovery + History Scan (Background, Parallel)

**If scope = "Historical + current conversation":** Launch ALL agents in background simultaneously, then immediately proceed to Phase 3.

**If scope = "Current conversation only":** Launch no agent. Run the fallback path scan (see "Agent Failure Handling") yourself, in one command, then proceed to Phase 3. Why: the agent cost 77,121 tokens and the run used nothing from its map.

### Discovery Agent (Explore, background — full scope only)

Prompt the agent to search for and catalog ALL config-like files at BOTH project and global levels:
- AGENTS.md / CLAUDE.md (project root, project .claude/, global ~/.claude/CLAUDE.md, and global ~/.gemini/config/AGENTS.md / ~/.codex/AGENTS.md)
- .claude/commands/ and .claude/skills/ directories (BOTH project-level AND global ~/.claude/commands/)
- .claude/agents/ directory
- .claude/rules/ directory (project-level)
- Shared frameworks, guardrails, style guides (shared/, frameworks/, etc.)
- Memory files: this project's `~/.claude/projects/[project-path]/memory/`, AND every other `~/.claude/projects/*/memory/` directory (cross-project memory). Tell the agent to list these with ONE command (`ls -d ~/.claude/projects/*/memory`), never one call per project folder: there are about 1,400 folders (2026-12-04: 1,401 tool calls, 64 minutes)
- Settings files: project .claude/settings.json, .claude/settings.local.json, global ~/.claude/settings.json, ~/.claude/settings.local.json
- Voice/brand files (vault/, brand/, etc.)
- Any other instruction-like .md files governing behavior

Return a "config map": list of files with purpose, organized by type AND level (project vs global).

### History Scan + Prior-Improve Cross-Check Agents (full scope only)

Full-scope-only branch (never runs in "Current conversation only" scope):
`Read ~/.claude/references/improve/full-scope-history-agents.md` for the
History Scan Agent prompt (background, cross-session feedback extraction) and the
Prior-Improve Cross-Check Agent prompt (audits whether prior `/improve` runs' accepted
changes actually landed). Launch both per that file, in parallel with Discovery.

The 'Question-class check' in that file runs in every scope, not only full: read `~/.gearbox-state/improve/standing-default-classes.json` (written weekly by `scripts/weekly_numbers.py`) and present each class in it as a 'Standing default' finding, following steps 2 to 7 of that check. If the file is missing or older than 14 days, note it in the details file and skip it. Only a full-scope run re-runs the counter itself.

## Phase 3: Current Conversation Analysis (Foreground)

**Announce:** "Analyzing current conversation for patterns, feedback, and techniques..."

Analyze the conversation already in context for:

| Signal | What to Look For |
|--------|-----------------|
| **Corrections** | User corrected behavior, said "no", "don't", "stop", asked to redo |
| **Praise** | User confirmed approach, said "yes", "perfect", accepted without pushback |
| **Friction** | Multiple attempts, confusion, back-and-forth to get it right |
| **Capability gaps** | User did things manually, asked for something assistant couldn't do |
| **Behavioral patterns** | Tone issues, over/under-explaining, wrong assumptions |
| **Targeted feedback** | Arguments passed to /improve — HIGHEST PRIORITY |
| **Repeated workflows** | Multi-step manual processes that could become a skill |
| **Techniques discovered** | Novel approaches that worked well — new methods, clever tool usage |
| **User interaction patterns** | User prompting styles that led to better/worse results |

**Capture the quote as you go.** Record every signal with the word-for-word text that
produced it — never a paraphrase. A finding with no quote cannot be presented (Phase 5,
gate 1), so a quote not captured here is a finding lost later.

**Read the whole session, not only what you still see.** Run `python3 ~/.claude/scripts/session_scan.py`
(it takes 1 to 2 seconds): it lists the failed, slowest and largest tool calls of this session and its subagents. Why: after
a compaction you see only the tail, and an automatic run missed two findings for that reason. Do not
write your own reader for this.

**Then score the agent's own conduct.** The table above reads the user's signals; the
conversation also shows the agent's. Read
`~/.claude/references/improve/transcript-scoring.md` and score the current
conversation against both rubrics — session waste, and artifact quality where code
was edited. Convert scores to finding candidates per that file's "From score to
finding" — a session with zero user complaints can still yield a Critical finding.

**Low-signal:** If minimal feedback in current conversation, say "No significant findings from this session" and proceed to history/config findings.

## Phase 4: Cross-Reference & Categorize

**Announce:** "Cross-referencing findings against config files..."

Wait for background agents to complete.

### Agent Failure Handling

After waiting for agents to complete, validate each result before proceeding:

**Discovery Agent (critical path):**
- If it fails or returns empty: fall back to hardcoded scan of known config paths directly in foreground:
  - `~/.claude/CLAUDE.md`, `~/.claude/commands/`, `~/.claude/skills/`, `~/.claude/agents/`
  - `.claude/settings.json`, `.claude/settings.local.json`
  - `~/.claude/projects/[project-path]/memory/`
- Announce: "Discovery agent failed — using fallback config path scan"

**History Scan / Prior-Improve agents (optional):**
- If they fail: gracefully degrade to current-conversation-only scope
- Announce: "History scan agent returned no results — skipping cross-session analysis for this run"
- Skip Phase 4b (Pattern Promotion) and Prior-Improve audit display

**Key principle:** Never silently proceed with incomplete data — always tell the user what was skipped and why.

**Stamp the full-scope run.** Only when scope is still "Historical + current conversation" here (no fallback to current-conversation scope for any reason, including a Prior-Improve agent failure) and the History Scan agent reported ALL THREE of `TRANSCRIPT SCAN: complete`, `REVIEW-FINDINGS SCAN: complete` and `ERROR-GROUPS SCAN: complete` (an empty but successful scan counts; a failed or unreadable one does not), run `mkdir -p ~/.gearbox-state/improve && touch ~/.gearbox-state/improve/last-full-scope`. Do not touch it after a current-conversation run or after a fallback. `hooks/improve-nudge.py` reads this path.

Then read each config file from the config map.

### 4a: Enforcement Gap Detection

Read `~/.claude/references/improve/enforcement-gap-detection.md` and run every check in it on each finding.

### 4b: Progressive Evolution (Pattern Promotion) — full scope only

**Skip this sub-phase entirely in current-only scope** (requires cross-session history).
Full content (the promotion rules): `Read ~/.claude/references/improve/full-scope-history-agents.md`.

### 4c: Config Health & Consolidation

Run ALL sub-checks against BOTH project-level and global-level configs from the Discovery Agent config map.

#### CLAUDE.md Budget — measured every run

Run it every time. The steps and the limits are in `~/.claude/references/improve/config-health-checks.md`, section "CLAUDE.md Budget — measured every run".

#### The remaining config-health sub-checks

Memory consolidation, rule and skill extraction, skill consolidation, cross-skill
consistency, the five-direction Content Placement Audit, skill budget monitoring,
skill description quality, CLAUDE.md structural validation and cross-level analysis:
`Read ~/.claude/references/improve/config-health-checks.md` and run every
check in it. Their findings enter Phase 5 like any other.

### 4d: Categorize All Findings

| Category | When to Use | Priority |
|----------|-------------|----------|
| **Targeted** | From user's explicit /improve args | 1st |
| **Critical** | Caused errors, repeated correction, enforcement gaps | 2nd |
| **Promotion** | Recurring cross-session pattern needing stronger rule | 3rd |
| **Content Misplacement** | From Content Placement Audit — content living in wrong config layer | 4th |
| **Improvement** | Enhancement to existing rules/skills/behaviors | 5th |
| **Technique** | Novel approach that worked — document for reuse | 6th |
| **Maintenance** | Config health: bloat, contradictions, staleness, budget, descriptions | 7th |
| **Reinforcement** | Worked well — strengthen existing documentation | 8th |
| **New Skill** | Repeated pattern that could become a dedicated skill | 9th |
| **User Coaching** | Gentle suggestion for better user-AI interaction | Last |

Skip findings that are already documented AND being followed.

### Confidence Scoring

Assign a confidence level to every finding as a secondary axis:

| Level | Criteria |
|-------|----------|
| **High** | 3+ supporting signals, or recurrence across 2+ sessions, or direct user correction |
| **Medium** | 1-2 signals from current session, or pattern match without direct evidence |
| **Low** | Speculative — inferred from config structure or best practices, no direct user signal |

**Scope note:** In current-only scope, "recurrence across 2+ sessions" is unavailable. Session-based signals cap at Medium unless there's a direct user correction. A 'Standing default' finding is the exception: it carries its own session count from the weekly file and keeps High.

Confidence doesn't change priority order (Critical still beats Improvement regardless of confidence), but helps the user decide scrutiny level — high confidence findings can be accepted faster, low confidence ones deserve more thought.

## Phase 5: Present Findings

### Evidence Gates — run on EVERY finding before it is presented

Three gates, in order. A finding that fails any one is **not shown to the user**.
Full rules, edge cases and the ledger's failure handling:
`Read ~/.claude/references/improve/evidence-ledger.md`.

1. **Verbatim quote (all findings).** Every finding presented MUST carry a
   word-for-word excerpt from a real source, cited. Three source kinds count, and which
   one applies is decided by where the finding came from:
   - **Conversation-derived** (Phases 3, 4a, 4b — signals, corrections, patterns): a
     quote from a real transcript or the current conversation, cited with its session.
   - **File-derived** (Phase 4c Config Health, Content Placement, Cross-Skill
     Consistency — findings produced by *reading config*, not by a user signal): the
     excerpt is the config text itself — the contradicting line, the stale reference,
     the misplaced section — cited as `path:line`. A memory note's `Remove-the-cause candidate`
     line is file-derived: the quote is that line, cited as its absolute `path:line`. A pure measurement (a line count, a
     file count) cites the measured file and the number, and states the command that
     produced it.
   - **Review-ledger-derived** (the History Scan's 'Plan review findings' step, for
     'Remove the cause' candidates): the excerpt is the finding's `summary` field word
     for word, cited as `_plans/<plan>/_verify_state/<file>.findings.ndjson:<line>`
     plus its `fid`.

   A finding with no such excerpt is **DISCARDED — never softened, never presented
   with hedged wording**. "I noticed a pattern" is not evidence. This gate demands a
   citation, not a user complaint: it does not remove the Low confidence tier, it
   forces a Low-confidence finding to point at the exact text it was inferred from.
2. **Two-session corroboration (new-rule findings only).** A finding whose edit only
   ADDS text — a new rule, memory file, skill or section — needs **2 distinct sessions**
   behind it. **Record this run's sighting FIRST, then count** the distinct `session`
   values among that gap's live sightings — this run's included. ("Record" means into
   the live ledger held in memory since Load Learnings; Save Learnings writes it to
   disk at the end of the run.)
   Order matters: counting before recording would demand two PRIOR sessions and make
   the gate fire on the third run, not the second. 2 or more → present. Below that, do
   not present it: say so in the run summary, naming the gap and the count ("1st
   sighting of `<key>` — needs a second independent session"). This is a hold, not a
   rejection; it graduates on a later run. Findings that strengthen, reword, move or
   delete existing text are exempt.

   The count is only as good as the gap key. Before minting a new slug, scan the
   ledger's existing keys for one naming the same gap and reuse it — see the ledger
   reference's "Matching a finding to a gap key".
3. **Rejection check (all findings).** Compare against the ledger's `rejections`. A
   match — same target file, substantially the same edit — is re-proposed ONLY with
   materially new evidence: a quote that is neither in that rejection's
   `evidence_then` nor from a session already represented there. If it clears the bar,
   state it explicitly in the finding ("rejected <date> because <reason>; new evidence
   since: <quote>"). If it does not, drop the finding.

**Budget check (not a fourth gate — the ledger is not involved).** While the global
CLAUDE.md is at or over its 5,000-token budget, a finding that adds text to it is
presented only with its offset named, per 4c's zero-sum rule. Findings targeting any
other file are unaffected.

Count what each gate removed — and what the budget check held — and write it in the details
file, so a quiet run is visibly a filtered run rather than an empty one.

### Rule-Writing Quality Standards

All proposed rule changes (the text written *into* config files) MUST:
- Start critical rules with **NEVER** or **ALWAYS**
- Lead with **WHY** so edge cases can be judged
- Use precise language: "try to" → "always", "consider" → "must"
- Include a concrete example when not self-evident
- Keep concise — one clear sentence beats a paragraph

### Proposal-Writing Standards (plain language for decisions)

The owner decides from the chat, and the agent builds from a details file. Write both.

**1. Details file first.** Write `~/.gearbox-state/improve/details/<YYYY-MM-DD>-<first 8 characters of the session id>.md` (add `-2` for a second run in the session). One section per finding, with the same number as in the chat:
- the headline and its tag, `[batch]` or `[own question]`, then `[Tier | Confidence | Source]`;
- `File:` and the exact `Proposed:` edit;
- the evidence: verbatim quote or `path:line` citation;
- the replay. **ALWAYS replay a proposed code fix or check on the case that caused it before you present it**, because a fix can miss its own case. Read the real order of events in the log or transcript, and state what the replay showed. Example: the approved rule read the active halt, but the halt was cleared 4 seconds before the limit was raised. **For a new hook or check, ALSO replay it over the last 7 days of records and state how often it fires, and how often the case is real,** because a replay on one case shows that it catches, not that it stays quiet. Example: a timer check approved on one case would have blocked 1,139 turn ends in 7 days; the narrower trigger blocks 118.

End the file with a `## Run record`: gate counts, held and dropped gaps, config-health figures, the audit of prior runs, skipped steps. Where this skill or a file in `references/improve/` says "in the finding", "in the run summary" or "report", it means this file.

**2. Then the chat.** `Read ~/.claude/references/shared/plain-decisions.md` now, and write the reply in its shape: the conclusion, then per finding a plain headline with **Today:**, **If you say yes:** and **If you say no:**. From the details file, the chat takes only its link, the one-line result of the prior-run audit (full scope), and one line for a failed or partial scan that weakens the conclusion.

### Presentation

**FIRST — Audit of Prior `/improve` Runs (full scope only)**

**Skip this section entirely in current-only scope.** Go straight to presenting findings.
Full scope: `Read ~/.claude/references/improve/full-scope-history-agents.md` for
the audit table format and the full-scope presentation order (it adds two leading
buckets — Drifted, Re-surfaced — before Targeted).

**THEN — List All Findings, Ask One Question (default mode; `/improve audit` is in step 5)**

1. **Print every finding as a numbered list in the chat**, in the shape of the Proposal-Writing Standards above. The tags stay in the details file. Decide `[batch]` vs `[own question]` from the first option the finding lists (the one 'Apply all' would apply) BEFORE you count: an enforcement-gap finding whose first option is a 'Remove the cause' that deletes is `[own question]`. List `[own question]` findings last, under the heading 'I ask about these separately'.
2. **Ask ONE question** (box or text: `plain-decisions.md`, 'The question')**:** 'Apply all N (Recommended)' / 'Review one by one' / 'Apply none'. The question names each change in one plain sentence, and the first option gives the expected time. N counts the `[batch]` findings only. If N is 0, skip this question and ask each `[own question]` finding on its own. A free-text answer that names numbers ('all except 3 and 7') applies the rest of the batchable findings and treats the named ones as excluded.
3. **What each answer does.**
   - 'Apply all N': apply each batchable finding as its 'Proposed:' line says. For an enforcement-gap finding that is the first option the finding lists (the first of the 4a order that is possible). 'Modify' is never part of 'Apply all'. Then ask each exception finding on its own, one question each (Accept / Reject / Modify), in presentation order.
   - 'Review one by one': ask every finding, exceptions included, with Accept / Reject / Modify. If 8+ findings, after presenting 5, ask: "Continue with remaining findings, or apply what we have so far?"
   - 'Apply none': apply nothing from the whole list, exceptions included, and ask nothing more. Write in the details file 'T findings declined as a set (B batch, E own question)'.
4. **Keeps its own question.** A finding keeps its own question when its edit (a) removes, demotes or moves existing text or a file out of where it lives: a deleted file or memory, a deleted or demoted rule, a Content Misplacement move, a 'Remove the cause' that deletes; or (b) adds a row to `hooks/command_rules.json`, or changes a hook, a permission or a deny entry in any settings file, including 'Settings hook' (their scope follow-up question stays); or (c) is a 'Remove the cause' candidate from a memory note (the grammar is in `evidence-ledger.md`, "The candidate line"): it always keeps its own question, so 'Apply all' never decides one; or (d) is a 'Standing default' finding: its question says in plain words what sessions will do without asking, and its first option starts with 'Apply this default (Recommended)'. An exception is applied only after its own yes; 'Apply none' declines it with the set.
   A candidate question: yes starts a session with the change as its brief (or prints the brief as a /plan-builder request where no session tool exists) and changes the line to `(open, started <date>: <name>)`; the brief tells that session to close the line as `(closed <date>: built <commit or plan>)` when its work merges. No closes the line as `(closed <date>: declined)` and records the normal rejection. 'Apply none', a skipped question or an ended run changes nothing, so the line waits for the next full-scope run.
5. **`/improve audit` never offers 'Apply all'.** Each audit deletion, demotion and correction keeps its own question (see `relevance-audit.md`).

**Order (current-only scope; full scope's order is in the reference file above):**
1. Targeted (from /improve args)
2. Critical → Promotion → Content Misplacement → Improvement → Technique → Maintenance → Reinforcement → New Skill → User Coaching
3. 'Standing default' findings from the weekly file (Improvement tier), after the rest

## Phase 6: Apply Changes

**Announce:** "Applying N approved changes across M files. Expected time: about X min; the longest step is Y."
Give the time before the first step whenever the apply needs tests, a pull request or a deploy.

**If any target file is under a Gearbox-managed `~/.claude` (a deploy target, not source):**
apply the edit in your source checkout and repeat your installation procedure. Project-level files and `~/.claude`'s own runtime state
(`projects/*/memory/**`, `_plans/**`) are unaffected by this rule — those are written
directly where found.

1. Group approved changes by file
2. Edit existing files with approved modifications
3. Create new files if needed (new memory entries, new skill stubs)
4. Apply each approved finding by its type. Hook conversions, rule extractions,
   memory merges, skill extractions, feedback memories, Content Misplacement moves
   and Skill Description rewrites each touch a second file (a settings file, the
   MEMORY.md index, the source the text left) and each has its own sequence:
   `Read ~/.claude/references/improve/apply-changes.md` and follow the
   recipe for every approved finding whose type appears there. A plain edit to an
   existing file needs nothing from that file.
5. Tell the user in the chat, per approved number and in the same plain words, what is different now and how to see it. Then append this table to the details file:

    ## Changes Applied

    | # | File | Change | Category |
    |---|------|--------|----------|
    | 1 | path/to/file.md | Brief description of what changed | Category |

    N changes across M files.

    - **File**: short relative path (not full absolute)
    - **Change**: concise action (e.g. "Added rule: …", "Strengthened: X → Y", "New memory: …", "Hook added: …", "Rule extracted: …", "Memory merged: …", "Skill created: …", "Content moved: …", "Description rewritten: …")
    - **Category**: tier from Phase 4d (Critical, Promotion, Content Misplacement, Improvement, etc.)
6. Record every outcome in the evidence ledger (written in Save Learnings) — in audit
   mode, with that mode's two carve-outs (`relevance-audit.md` Step 6):
    - **Batch answers:** every finding applied by 'Apply all' is an Accepted outcome. A number named in a free-text answer is a Reject with the reason 'excluded by number, no reason given'. 'Apply none' is NOT a rejection: write no entry to `rejections`, keep the gap sightings.
    - **Accepted** (or Modified — a Modify is an acceptance, not a rejection): set that
      gap's `retired` to today. The rule now covers it. An open candidate line for that gap
      stays open: the retired match never drops it (`evidence-ledger.md`, "The candidate line").
    - **Rejected**: append to `rejections` — the edit summary naming the target file,
      today's date, every verbatim quote that supported it this run (`evidence_then`),
      and the user's stated reason ("no reason given" if they gave none, never invented).
7. Ask if user wants to commit changes

## Save Learnings

After Phase 6 completes (regardless of whether any changes were applied), write BOTH
files — the ledger first.

**1. Evidence ledger `~/.claude/improve-ledger.json`.** **ALWAYS re-read `~/.claude/improve-ledger.json` from disk immediately before writing** (another session or `gearbox deploy` may have updated it since Load Learnings), merge this run's new sightings (gate 2), retirements and
rejections (Phase 6 step 6) into that fresh copy, and write it back. **Write it even when nothing was applied and even when no
finding was presented** — the held-back sightings are the whole point, and a run that
only saves on success loses them. Schema and rules:
`~/.claude/references/improve/evidence-ledger.md`. **ALWAYS add a sighting with `python3 ~/.claude/scripts/improve_ledger.py add-sighting --key K --session S --quote Q` and retire a gap with `python3 ~/.claude/scripts/improve_ledger.py retire --key K --layer shape|check|text`, never by hand:** a hand-written write that indexed `gaps` by name was dropped with no error and hand-written dict `retired` values crashed `pyramid_metrics.py`.

**Full-scope stamp:** already touched in Phase 4 after Agent Failure Handling (`~/.gearbox-state/improve/last-full-scope`); nothing to do here, and never touch it after a fallback or current-conversation run.

**2. Learnings `~/.claude/improve-learnings.md`:**

1. Read current file (or create if first run)
2. Append new entry under `## Recent Runs`:
   - Date of run
   - Acceptance rate by category (e.g., "Critical: 3/3 accepted, User Coaching: 0/2 accepted"), counting individually answered findings only
   - Batch-accepted findings as their own count (e.g., "Batch: 14 accepted"), apart from the per-category rates
   - Any "Modify" choices that reveal preferences (e.g., "user softened NEVER→SHOULD for style rules")
   - Detected patterns (e.g., "user prefers hooks over rule strengthening")
3. If file exceeds 80 lines or 25,000 bytes (check both with `wc -lc`: a line limit alone let it grow to 49,908 bytes, and a larger file reaches a run as a 2 KB preview): summarize oldest raw entries into `## Patterns` section at the top (e.g., "3 runs rejected User Coaching tier → pattern: deprioritize"), then delete those raw entries
4. Save updated file

**File structure (for first-run creation):**
```
# Improve Learnings

## Patterns (summarized from older runs)

## Recent Runs
### YYYY-MM-DD
- Acceptance: Critical 3/3, Improvement 2/4, User Coaching 0/1
- Modify signal: User changed "NEVER" to "Avoid" in a style rule
```
