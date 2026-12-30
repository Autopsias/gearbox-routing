# Full-scope history agents + cross-session mechanics

## Contents

- History Scan Agent (general-purpose, background — full scope only)
- Prior-Improve Cross-Check Agent (general-purpose, background — full scope only)
- Question-class check — every scope
- Phase 4b: Progressive Evolution (Pattern Promotion) — full scope only
- Phase 5 presentation: Audit of Prior `/improve` Runs — full scope only

Read this when scope = "Historical + current conversation" (the full-sweep path).
When scope = "Current conversation only", only the section "Question-class check — every
scope" below applies: all of its steps 2 to 7, including the `--members` answer check and
the evidence-ledger read, which are local reads. Otherwise no agent runs (the
fallback path scan replaces the Discovery Agent), and Phase 4b / the Prior-Improve audit / cross-session confidence rules are
skipped entirely per the main command file.

## History Scan Agent (general-purpose, background — full scope only)

Prompt the agent to:

1. Write a bash script that:
   - Lists .jsonl session files from `~/.claude/projects/[project-path]/`
   - Sorts by modification date, takes 5 most recent (excluding current session)
   - For each file, extracts ONLY owner prompts: records with `type "user"` (Claude Code never writes `human`) whose message content is a string or a `text` block. Tool results share the `user` type (their content is a `tool_result` block): skip them, and skip assistant responses and tool calls
   - From user messages, filters for feedback signals:
     - Corrections: "no", "don't", "stop", "not that", "wrong", "actually", "instead"
     - Praise: "yes", "perfect", "exactly", "great", "love", "nice"
     - Explicit feedback: "improve", "better", "should", "could you", "I wish", "next time"
     - Frustration: repeated requests, "again", "I already said"
   - Saves extracted messages with session date to a temp file
   - No cap on signals — let all relevant feedback through

2. Read temp file and organize findings:
   - Tag each with: session date, brief context quote
   - Group by type: corrections, praise, friction, capability gaps
   - Note recurring patterns across sessions (same feedback 2+ times = promotion candidate)

3. Score each sampled session against the two rubrics in
   `~/.claude/references/improve/transcript-scoring.md` — session waste, and
   artifact quality where the session shows code edits. The evidence is on the AGENT
   side of the transcript: extract it cheaply with grep (repeated identical commands,
   error-then-retry runs, tool-call density), never by reading a transcript in full.
   Count only calls the model made: skip an assistant record whose `message.model` is `<synthetic>` (it has `isVirtual: true` and 0 tokens). A Code Mode script made that call inside one REPL call.
   Return one label per rubric per session, each with the verbatim moment that drove
   it, cited with its session.

4. **Plan review findings** (full scope only). Find what the plan reviews flagged in the last 30 days and group it by cause. Read `<target repo>/_plans/*/_verify_state/*findings.ndjson` with one short script that writes a temp file. Rules:
   - **Window:** use the date suffix of the plan directory name (`YYYY-MM-DD`), never file mtime: the files are git-tracked and a checkout resets mtime. Plans still running in a worktree (`<repo>/.plan-worktrees/<plan>` exists, or a suffixed one such as the land worktree `<repo>/.plan-worktrees/<plan>__land-<id>`) are not counted; say so in the output.
   - **Valid row:** a line counts only when it parses to a dict with `kind == "finding"`, `fid` a non-empty string, `attempt` an int (not a bool) and `summary` a non-empty string. Reject every other finding-shaped or unparseable line, and report the number of rejected lines and the files they came from. Never skip silently.
   - **One row per finding:** per (plan, `fid`) keep the row with the highest `attempt`; on equal attempts keep the later line in the file.
   - **Keep every `status` and every `new_in`.** A fixed or noted finding was still a real occurrence. `new_in == "outside"` means outside the CURRENT rework attempt's change (`skills/plan-execute/scripts/llm_review_ledger.py`), not outside the plan, so dropping it loses real defects.
   - Extract plan, file, line, severity and summary.
   - **Group by cause**, not by wording or severity. Write every finding's class to a file (`plan<TAB>fid<TAB>class`) so the grouping can be recounted.
   - **A cause seen in 3 or more distinct plans** becomes a finding candidate of type 'Remove the cause' (`skills/improve/SKILL.md` section 4a; `transcript-scoring.md` already defines it, do not copy it). It names: the exact automatic check that would catch it (a lint rule, a test, a guard); three verbatim summaries from three DIFFERENT plans, each cited as its ledger `path:line` and `fid` (the review-ledger source kind of gate 1), as the gate 1 quote; and the plan count. A cause in 2 plans is not proposed.
   - **Covered is not proposed.** Report a class as covered only when the check that prevents it exists AND is invoked: cite the check's `file:line` and the gate, hook or test run that calls it. A grep hit in a comment, a fixture or an unused function is not coverage.
   - **Open memory candidates:** list every line in the target project's memory notes (`~/.claude/projects/<project>/memory/`) that starts with the prefix `Remove-the-cause candidate (open` (not the literal with a closing bracket: it must also match `(open, 3rd time)` and `(open, started ...)`). Keep every open line there with no filter, because some name no file. Skip a `started` line for 30 days from its date, then present it again. When the project under review is your-private-harness, also read the other project folders in `~/.claude/projects/*/memory/`, skipping folders whose name contains `-claude-worktrees-`; from these keep a line only if it names a path tracked here (`git ls-files`), or a bare file name that exactly one tracked file has (`finish_record.py` passes, `run.py` with 7 files does not). The grammar is in `evidence-ledger.md`, "The candidate line". Each open line is its own 'Remove the cause' finding, never merged. Its gate 1 quote is the line, cited as its absolute `path:line` (file-derived).
   - Write the extraction as one script and run it against a small fixture tree first (a cause in 2 plans and one in 3, a duplicate `fid`, a tie, a null `fid`, a string `attempt`, a truncated line, a plan older than 30 days) before the real run.

5. **Error groups** (full scope only). Find failed tool calls that repeat across Transcripts. Run exactly one of these two lines, once, in one shell. In your-private-harness: `PROJECT_FLAG=""; python3 ~/.claude/scripts/tool_error_clusters.py --days 30 --json $PROJECT_FLAG || python3 ~/your-private-harness/scripts/tool_error_clusters.py --days 30 --json $PROJECT_FLAG`. In any other project, the same line with the first assignment changed to `PROJECT_FLAG="--project=<this project's folder slug>";` (write it with `=`: every slug starts with `-`, and `--project -Users-...` fails with an argparse error). The window is a fixed 30 days, matching the nudge. Report each group with its source, counts and cited examples (transcript, line, excerpt). A group whose cause lives in another repository is listed as `cause elsewhere: <repo>` with no edit proposed. If both commands fail or the output is not valid JSON, report `ERROR-GROUPS SCAN: failed (<why>)` — never an empty list. The caller turns each group into a 'Remove the cause' candidate under the rule in `transcript-scoring.md`.

6. **Completion lines.** End your report with one line per scan, exactly: `TRANSCRIPT SCAN: complete` or `TRANSCRIPT SCAN: failed (<why>)`, `REVIEW-FINDINGS SCAN: complete` or `REVIEW-FINDINGS SCAN: failed (<why>)`, and `ERROR-GROUPS SCAN: complete` or `ERROR-GROUPS SCAN: failed (<why>)`. An empty but successful scan is `complete`. A scan that failed or could not read its files is `failed`. The caller touches `~/.gearbox-state/improve/last-full-scope` only when ALL THREE say `complete` (see `skills/improve/SKILL.md`, Phase 4).

Return categorized findings with source citations. Concise summaries, not raw data.

## Prior-Improve Cross-Check Agent (general-purpose, background — full scope only)

Launch this as a 3rd background agent in parallel with Discovery and History Scan. Its job: audit what prior `/improve` runs recommended and whether their accepted changes actually landed.

For each session file identified by History Scan, check if `/improve` was invoked in that session (`grep -l "/improve"` on the .jsonl). For every session where it was:

1. **Extract the "Changes Applied" summary table** from the run's details file (`~/.gearbox-state/improve/details/`, named in the run's own message), or for runs before 2026-12-24 from the final markdown table in the chat. If no table is present, parse the AskUserQuestion responses, in this order of shapes. 'Apply all N': every `[batch]` finding of the details file (before 2026-12-24: of the numbered list in the assistant message just before the question) was accepted, except numbers named as excluded; each `[own question]` finding takes the answer of its own question (never read as accepted from the batch answer). 'Apply none': none accepted. Free-text numbers ('all except 3 and 7') are resolved against that printed list. 'Review one by one': per-finding Accept/Reject/Modify. Capture: recommendation text, target file, decision.

2. **For each Accepted recommendation**, verify the proposed change actually landed:
   - Read the target file mentioned in the recommendation.
   - Grep for the key phrase / rule text that was supposed to be added.
   - Mark as **Verified Implemented** (key text present), **Drifted** (file exists but text missing or modified), or **Missing** (target file doesn't exist).

3. **For each Skipped / Rejected recommendation**, flag for re-surfacing:
   - Original date + session ID
   - What was recommended and why declined (if captured from user's notes)
   - Whether the underlying friction has recurred since (cross-reference with current History Scan signals)

Return a structured report:
- **Prior `/improve` runs:** N (list dates)
- **Verified implemented:** X (no re-action needed — surface to user for confidence/audit trail)
- **Accepted but drifted/missing:** Y (needs re-application)
- **Previously skipped but still signaling:** Z (re-surface as current-run findings)

Return only the report above. Cite session dates and target files.

## Question-class check — every scope

The weekly numbers run (`scripts/weekly_numbers.py`) runs step 1 and writes the classes with status PASS to `~/.gearbox-state/improve/standing-default-classes.json`: `{"at": <iso time>, "days": 30, "classes": [{slug, key, n, first, pct, sessions}: n = questions asked, pct = share answering the first option]}`. In a default or `current` run, read that file instead of running step 1, then do steps 2 to 7 for each class in it. A full-scope run runs step 1 itself. The file lists classes only; steps 4 and 5 (the answer check) still decide whether a default is proposed.

Counts the questions agents asked you and proposes a standing default for a class you answer the same way almost every time. It counts AskUserQuestion calls, plus two forms with no tool call: a message that ends in a numbered or lettered option list that you answer with only a pick ('1', 'option 2', 'B, fix everything'; a bare 'yes' or 'no' counts only when exactly one option label starts with that word), and a next-step button (`mcp__ccd_turn__wrap_up`) that you answer with its label. These count as answered questions, are classed by the same rules, and keep the same exclusions and bar.

1. **Run it.** `python3 ~/.claude/scripts/improve_ask_classes.py --days 30`. That file exists there only after `gearbox deploy`; if it is missing, run the same file from `~/your-private-harness/scripts/`. (`--days` is the real flag: a bare `30` is rejected.)
2. **Read the evidence ledger first.** For a class with an adopted default (gap `standing-default-<class-slug>` with `retired` set) or a rejected one (a rejection whose edit starts 'Standing default for <class-slug>'), re-run with `--after <that date>`. The count restarts at adoption or rejection: an adopted default that agents ignore shows up again as an 'Ignored default' (see `evidence-ledger.md`, 'Matching a finding to a gap key'), and a rejected one needs a fresh pass of the bar.
3. **Each class with status PASS** becomes one finding of type 'Standing default' (tier Improvement, confidence High). It names the class, its count and sessions, three verbatim member questions (the gate 1 quote), the proposed default text and its target file. Find the target file by grepping a verbatim member question across tracked files (`commands/`, `skills/`, and the repo of the project directory where it was asked). The project directory only says where it was asked, not who owns it. A class with no match, or a match in another repo, is reported and not edited from here. The default text names the class, the default answer, and the sentence 'state the default taken in one line'.
4. **Answer check, mandatory before any finding.** Run `--members <slug>` and read EVERY member's first option. State in one sentence the one answer they all express. If the first options contain opposite decisions (for example 'Retry' and 'Stop'), split the class ONLY by a condition visible before the answer is known (a header, a named repo or plan, a phrase in the question text). Each part then gets its own slug `<class-slug>--<condition-slug>`, its own count against the bar and a default text that states its condition. If no such condition separates the opposite answers, report 'answers split, no condition' and propose no default; never propose two defaults for one question. A class's 95% first-option rate is agreement with the agent's own recommendation, not proof of one answer. The finding lists the number of members per answer group.
5. **Model-read classes.** A class that only a model read (from `--candidates`) must list all its members and pass the same per-member excluded check by hand. Never propose a default for a class with status NEAR, NO or EXCLUDED, and never lower the bar to make one pass.
6. **Gates.** Gate 2 is satisfied by the class's own 3 or more sessions; record a sighting for gap `standing-default-<class-slug>` as gate 2 does. Gate 3 applies as for any finding: record a rejected default with the edit 'Standing default for <class-slug> in <target file>'.
7. **Own question.** A 'Standing default' finding keeps its own question (see 'Keeps its own question' in `skills/improve/SKILL.md`). The question names the default text and the target file; its first option starts with 'Apply this default (Recommended)' so the module counts it as class 1b. The module never lists class 1b as eligible.

Known limit: nothing re-confirms an adopted default later; the since-adoption count is the only check.

## Phase 4b: Progressive Evolution (Pattern Promotion) — full scope only

When history scan shows the same feedback across 2+ sessions, suggest PROMOTING:
- Memory file → CLAUDE.md rule
- Buried rule → top of CLAUDE.md with NEVER/ALWAYS emphasis
- Implicit pattern → explicit documented rule with examples
- Soft guideline → hard rule with enforcement language

## Phase 5 presentation: Audit of Prior `/improve` Runs — full scope only

Write the Prior-Improve Cross-Check report into the details file as an audit trail:

```
## Audit of Prior /improve Runs

| Date | Recommendations | Implemented | Drifted | Skipped |
|------|----------------|-------------|---------|---------|
| 2026-04-11 | 6 | 6 ✅ | 0 | 0 |
| 2026-04-09 | 5 | 3 ✅ | 1 ⚠️ | 1 (re-surfaced below) |
```

In the chat, give the result in one plain line before the new items ("All 27 changes from earlier reviews are still in place"). A change that is missing, and a skipped item that is worth a second look, becomes a numbered item of its own. NEVER silently drop prior findings.

Presentation order in full scope adds two leading buckets before Targeted:
1. Drifted items (prior accept didn't land — needs re-application)
2. Re-surfaced previously-skipped items (with note: "previously skipped on [date]")
3. Targeted (from /improve args)
4. Critical → Promotion → Content Misplacement → Improvement → Technique → Maintenance → Reinforcement → New Skill → User Coaching

## Private local observations and corroboration boundary (LEARN-02)

Full-scope history scans and focused local observations (`scripts/improve_evidence.py`)
stay strictly separate from approved durable rules:

- **One episode, one sighting:** Retries, copied transcripts, resumed tasks, child
  agents, reviewers, and generated examples never corroborate their originating
  session.
- **Verify before presenting:** Local observations hold only opaque references; reopen
  and hash-verify the local source excerpt before presenting any candidate. Missing
  or mismatched evidence holds the candidate.
- **Verify before retiring:** A prior accepted proposal, bulk response, or silence
  does not prove a fix worked. Retire only after a later eligible result verifies
  the fix, and reopen a recurring cause when new independent evidence arrives.
- **Project and environment isolation:** Test, development, and real observations stay
  disjoint, and unrelated projects never read each other's local observations.
