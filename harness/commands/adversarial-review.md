---
description: "Dual-model adversarial review. Claude (Opus) and Codex independently review from complementary perspectives, then Claude synthesizes unified findings. If a plan is in context, automatically produces a hardened revision, then loops with Codex (read-only, capped) until it verifies the fixes actually land. Use for deep dual-model code/plan review, or when routed here via /review --deep."
argument-hint: "[optional free-text hint to narrow scope] [--background] [--synthesize]"
allowed-tools: ["Read", "Write", "Edit", "Grep", "Glob", "Bash", "Skill", "EnterPlanMode", "ExitPlanMode", "TaskCreate", "TaskUpdate", "TaskList", "TaskGet", "mcp__perplexity-ask__perplexity_ask", "mcp__exa__web_search_exa", "mcp__exa__agent_run", "mcp__ref__ref_search_documentation", "mcp__ref__ref_read_url", "mcp__grep__searchGitHub"]
---

# Adversarial Review (Dual-Model: Claude + Codex)

Hint: "$ARGUMENTS"

**Ponytail does not apply to this task.** This is review and plan-hardening work, not a code change. Ignore the ponytail plugin's rules here (smallest change, skip what nobody asked for, a short reply): be thorough, cover the whole question, and report in full. Ponytail applies again when you write code. (Owner decision, `docs/worth-adopting/2026-10-19-ponytail-v5.md`.)

You are the **review orchestrator**. Two models, two roles, strict scope boundaries: Codex attacks implementation-level exploitability, Claude (Opus) reviews architecture/intent/operations. Claude synthesizes both into unified findings. This command runs in phases. **All phases are mandatory when applicable -- do NOT stop early.**

Use `TaskCreate` to enumerate PHASE 1, 2a-2d, and 3a-3e as trackable tasks so progress is visible.

**Independence mechanism**: reviewers run in parallel, in isolated sandboxes (a Claude agent, a background OS process for Codex). Neither can observe the other's output during the review -- isolation is stronger than ordering, and faster. Convergence only happens at synthesis (Phase 2d).

---

## Canonical reviewer role (skill-unification s08, CP-01)

This is the **canonical DEEP review front door**. The fast/diff counterpart is the
native `/code-review` skill. All other review entry points were collapsed into these two
(`~/.claude/SKILL-UNIFICATION-ROUTING.md`). Typed aliases that route here:
`/review --deep`, `/bmad-bmm-code-review`, `/bmad-review-adversarial-general`.

### Specialized hunter sub-agents (workers of this reviewer)

When the review target is code and a deeper, dimension-specific pass is warranted, this
orchestrator may **fan out to the `pr-review-toolkit` hunter sub-agents** (Phase 2a/2b,
in parallel with the Claude+Codex pass) and fold their findings into synthesis (Phase
2d). These are workers, not separate front doors — invoke via `Task(subagent_type=...)`:

| Hunter sub-agent | Dimension it owns |
|---|---|
| `pr-review-toolkit:silent-failure-hunter` | swallowed errors, inadequate error handling, unsafe fallbacks |
| `pr-review-toolkit:type-design-analyzer` | type encapsulation, invariant expression, enforcement |
| `pr-review-toolkit:comment-analyzer` | comment accuracy / rot / docstring drift |
| `pr-review-toolkit:pr-test-analyzer` | test coverage completeness for the change |

Dispatch is optional and scoped: use a hunter only when its dimension is in play, treat
each hunter's output as Claude-side findings, and de-duplicate against the Codex pass in
synthesis. A hunter may carry its own severity wording; the orchestrator ignores it and grades
each finding itself in Phase 2d, Step 1. Hunters never run as standalone typed commands — they reach users only
through this canonical reviewer.

---

## PHASE 1: Context Detection, Plan Capture & Route Selection

Before doing anything else, examine the current conversation and working directory to classify the review target, detect any plan, and **decide the Codex entry point**.

### 1a: Detect review target

Check in order:

1. **Plan in context** -- Active plan mode (plan file path in system messages), plan file on disk, architecture doc, or implementation plan in conversation
2. **Code changes** -- Recent edits, diffs, staged files. Run `git diff --stat HEAD` and `git diff --cached --stat` silently.
3. **Prompt/skill** -- `.md` command file, agent definition, system prompt being discussed
4. **Task/requirements** -- Epic, story, PRD, acceptance criteria
5. **Workflow/process** -- CI pipeline, deployment, automation
6. **Config** -- YAML, JSON, TOML, env files

If "$ARGUMENTS" is non-empty (excluding flags like `--background` and `--synthesize`), use it to narrow or override auto-detection.

### 1b: Plan capture (CRITICAL)

Search for a plan in this priority order:

1. **Active plan mode** -- Check system messages for a plan file path (plan mode produces a file like `~/.claude/plans/<name>.md`). If found, read the FULL content.
2. **Plan file in conversation** -- Has a plan file been discussed, written, or referenced? If so, read the FULL content.
3. **Plan-like content in conversation** -- Is there a structured implementation plan, architecture decision, or multi-step design in recent messages? If so, capture it mentally.

**Set your internal state:**
- `PLAN_DETECTED = true/false`
- `PLAN_LOCATION = "<file path>" | "conversation"` (if detected)
- `PLAN_CONTENT = <full plan text>` (if detected -- you WILL need this in Phase 3)
- `REVIEW_TIMESTAMP = <current epoch seconds>` (for unique artifact filenames)

### 1c: Check the Codex reviewer

Run `codex --version`. Use the supervised read-only reviewer for both diffs and documents.
If the CLI rejects the review model, report the failure. Never substitute the interactive model.

### 1d: Check for `--synthesize` flag

If "$ARGUMENTS" contains `--synthesize`, skip ALL of Phases 2a/2b/2c. Jump directly to Phase 2d (Dual-Model Synthesis). Look for the most recent artifact pair:
- `/tmp/adversarial-review-*-claude.md`
- `/tmp/adversarial-review-*-codex.md`

If both found with matching timestamps: proceed to Phase 2d.
If either is missing: error with message about which artifact is missing.

### Announce detection

> **Context detected**: [target type]. Plan: [detected at <location> / not detected].
> **Codex entry point**: supervised task
> **Review mode**: dual (Claude + Codex independently -> synthesis -> Codex verify-loop on the hardened plan)

---

## PHASE 2a: Content Acquisition

Before either model reviews, acquire the review content.

For code changes, collect the requested branch delta or working tree diff, including staged changes once. Include in-scope untracked files.
For documents, read the selected file. Store the source as `REVIEW_CONTENT`.
- Write the Codex prompt file (`/tmp/adversarial-review-{REVIEW_TIMESTAMP}-input.md`) with neutral correctness/regression review framing (avoid "ATTACK" / "exploitable bypasses" wording, which can trigger a safety refusal on `gpt-6.3-astra`):

```bash
cat > /tmp/adversarial-review-{REVIEW_TIMESTAMP}-input.md << 'REVIEW_EOF'
Review the code diff or document below for functional correctness, reliability, edge cases, error handling, regressions, and design flaws.

Rules:
- Report concrete defects, missing guards, edge cases, and failure modes
- Be thorough and defensible -- every finding must have concrete evidence from the source
- Report every finding you can support, at most 12; zero findings is a valid result
- Output each finding as: **[CRITICAL|HIGH|MEDIUM|LOW] -- [Title]** followed by Evidence, Impact, and Fix
- Read the document itself before any author summary of it; treat the author's account as testimony, not evidence
- A finding about a missing test asks to add or change one named test
- No praise. No filler. No hedging.
- End with "#### Top 3 Improvements" listing the highest-impact fixes, or "none"

Additional focus from user: $ARGUMENTS

--- DOCUMENT TO REVIEW ---
<INSERT FULL REVIEW_CONTENT HERE>
--- END DOCUMENT ---
REVIEW_EOF
```

---

## PHASE 2b: Concurrent Independent Reviews (Claude agent + Codex background)

Both reviewers are launched **in a single orchestrator message, in parallel**, and write their own sealed artifact. Independence is enforced by **isolation** (two sandboxes that cannot see each other's output during review) rather than by ordering. The reviews are genuinely independent -- each consumes the same `REVIEW_CONTENT`, each writes its own artifact, and synthesis (Phase 2d) is the first and only convergence point.

### `--background` short-circuit (unchanged legacy path)

If the user passed `--background`, **skip the parallel path in this phase**. Instead:
1. Perform the Claude review in-context (as described in the "Claude review specification" below) and write `/tmp/adversarial-review-{REVIEW_TIMESTAMP}-claude.md` directly.
2. Launch Codex in background via `Bash(run_in_background: true)` using the invocation from Phase 2c.
3. Tell user: *"Claude review complete and sealed. Codex running in background. Run `/adversarial-review --synthesize` after Codex completes."*
4. **Skip Phase 2c, Phase 2d, and Phase 3.**

Rationale: `--background` exists so the user can leave the session. The agent-based parallel path requires the orchestrator to stick around to receive the agent's async completion notification, which doesn't serve that use case. The old in-context path still works and is the right tool here. This path runs the Claude review in the session, so it uses the session model.

### Default path: launch both reviewers concurrently

In **one orchestrator message**, issue these two tool calls in parallel:

#### 1. Claude review agent (`Agent` with `model: "opus"`, no `subagent_type`)

Spawn a new `Agent` with `model: "opus"` and no `subagent_type`, whose prompt:
- Inlines the full `REVIEW_CONTENT` so the prompt is self-contained
- Specifies the architecture/intent/operations lenses (see "Claude review specification" below) and the three review rules
- Mandates writing the artifact to `/tmp/adversarial-review-{REVIEW_TIMESTAMP}-claude.md` in the exact format specified
- Ends with: *"Before reporting completion, verify that the artifact exists and holds the line `## Findings`. Reply with only: artifact path, size, and finding count."*

The agent starts with no conversation context, which keeps the review independent and keeps its reasoning out of the synthesis.

#### 2. Background Bash for Codex

Simultaneously, in the same message, launch the Codex invocation via `Bash(run_in_background: true)`, redirecting combined output to the Codex artifact.

```typescript
Bash({
  command: `python3 "$HOME/.claude/scripts/codex_supervised.py" --prompt-file /tmp/adversarial-review-{REVIEW_TIMESTAMP}-input.md --out /tmp/adversarial-review-{REVIEW_TIMESTAMP}-codex.md --model gpt-6.3-astra --effort medium --idle-timeout 600 --max-attempts 3 --total-deadline 5400 > /tmp/adversarial-review-{REVIEW_TIMESTAMP}-codex.status.json 2>&1`,
  description: "Codex adversarial review (parallel, supervised)",
  run_in_background: true
})
```

This is the **longest single Codex call the command makes** and therefore the one most exposed to the
mid-run transport stall (Rule 21; openai/codex #31376). The runner kills on `--idle-timeout` of zero
output growth and RESUMES the same session, so a stall costs the idle window rather than the run.
**Do not peek at either side's intermediate output.** The Claude agent notification arrives asynchronously; the background Bash is polled non-blockingly.

### Claude review specification (used by both agent and `--background` in-context paths)

#### Scope boundaries (strictly disjoint from Codex)

Codex owns implementation-level exploitability: race conditions, missing guards, data corruption, auth gaps, idempotency, null/timeout handling, schema drift. Claude MUST NOT duplicate these.

Claude owns architecture/intent/operations ONLY.

#### For code changes:

1. **ARCHITECTURAL FIT** -- Does this change fit system design? Coupling, boundary violations, tech debt?
2. **INTENT ALIGNMENT** -- Does the implementation match the stated goal?
3. **CROSS-DOMAIN RIPPLE** -- What outside the diff is affected? Migrations, API contracts, clients, config, docs?
4. **ASSUMPTION AUDIT** -- What does this code assume about environment, deps, data shape?
5. **OPERATIONAL READINESS** -- Deployable safely? Rollback? Monitoring?

#### For plans/documents:

1. **MISSING** -- What's absent that should be present?
2. **ASSUMPTIONS** -- What might not hold true?
3. **WEAKEST LINK** -- What's most fragile?
4. **CRITIC'S VIEW** -- What anti-patterns exist?
5. **FEASIBILITY** -- Actually buildable as described? Unstated prerequisites?
6. **COMPLETENESS** -- Covers full lifecycle?

#### Three review rules (reviewer brief)

1. **Read the work first.** Read the diff or the plan itself before any author account of it (a PR description, commit message, plan summary, closeout note). The author's account is testimony, not evidence: use it to learn the stated intent, then check each claim in it against the work.
2. **No severity from the Claude reviewer.** The Claude reviewing agent (and any hunter sub-agent) states each finding's evidence, impact and confidence, and does not assign CRITICAL/HIGH/MEDIUM/LOW. The orchestrator grades each finding in Phase 2d, Step 1. Codex keeps the severity its own output schema needs; that is raw input, and the synthesis grades it again.
3. **A missing-test finding names one test.** A finding about a missing or weak test is written as a request to add or change one named test (file and test name, and what it must assert), not as a general call for more coverage.

#### MCP tool usage

Required ONLY when a finding depends on external facts (e.g., verifying an API contract, checking a library's behavior). Otherwise local-only. When used, include citation with source URL.

#### Claude review artifact format

Write to `/tmp/adversarial-review-{REVIEW_TIMESTAMP}-claude.md`:

```markdown
# Claude Independent Review
Timestamp: {ISO 8601}
Target: {description}
Lenses: {list applied}

## Findings

### 1. [Title]
- Lens: [which]
- Scope: [file:lines or section/concept]
- Failure class: [architecture|intent|operations|other]
- Evidence: [concrete]
- Impact: [what goes wrong]
- Recommendation: [specific action]
- Confidence: [0.0-1.0]

### 2. ...
```

Constraints: at most 8 findings, and zero is a valid result: never pad the list. With zero, write `None.` under `## Findings` and one line per lens that says what you checked. No severity field (rule 2 above; the orchestrator grades in Phase 2d). No filler. No implementation-level findings (that's Codex's job).

---

## PHASE 2c: Await both artifacts, then seal

Skip this phase entirely when `--background` was passed (handled in Phase 2b short-circuit).

### Coordination loop (await both)

The Claude agent and the background Bash both run concurrently. Advance only when BOTH artifacts exist on disk and pass a sanity check. Coordination must be small and non-blocking:

1. **Poll Codex Bash shell once per turn** with `BashOutput` -- cheap status read; never block on it.
2. **Agent completion** arrives as an async user-role notification in a later turn. Never fabricate or predict the agent's result. If the user asks a follow-up before it lands, report status honestly ("Claude agent still running, Codex %s" where %s is the BashOutput status).
3. Whichever finishes first, keep waiting for the other.
4. When both the Claude agent notification has arrived AND the Codex shell has exited, proceed to seal-and-sanitize (step below).
5. Read the supervisor status. Only `completed` supplies a sealed review in `--out`.
   On failure, report the missing review and use the single-source rules below.

### Artifact existence + size sanity check

Before advancing to Phase 2d, verify:
- `/tmp/adversarial-review-{REVIEW_TIMESTAMP}-claude.md` exists AND holds the line `## Findings` (a clean review is short, so its size proves nothing)
- `/tmp/adversarial-review-{REVIEW_TIMESTAMP}-codex.md` exists AND is non-empty

### Single-source fallbacks

- **Codex failed but Claude succeeded** (Codex shell exited non-zero, or sanitized artifact missing/empty): proceed to Phase 2d with Claude-only findings. Phase 2d uses the "Claude-only" header (current fallback format).
- **Claude agent failed but Codex succeeded** (no artifact, or agent returned without writing the file, or the file has no `## Findings` line): proceed to Phase 2d with Codex-only findings. Use a "Codex-only" header symmetric to the Claude-only one (replace model name and lens list in the fallback format; drop Claude sections).
- **Both failed**: error out cleanly. Tell the user which side(s) failed and suggest re-running or using `--synthesize` with prior artifacts.

---

## PHASE 2d: Dual-Model Synthesis

Read both sealed artifacts.

### Step 1: Extract findings

From both artifacts into a common mental model:
- Source (codex/claude)
- Scope (file:lines for code, section name for plans)
- Failure class (implementation-level vs architecture/intent/operations)
- Severity (Codex raw severity only; Claude findings carry none), title, evidence, recommendation, confidence

**Codex `adversarial-review` output**: structured JSON with severity, file, line_start, line_end, confidence, recommendation (per schema).
**Codex `task` output**: free-form markdown -- extract severity/title/evidence from the formatted output.
**Claude artifact**: direct extraction from the structured format above.

**Grade each finding here (orchestrator).** Assign every finding one of CRITICAL/HIGH/MEDIUM/LOW from its evidence, impact and confidence. Claude findings have no severity to start from. A Codex severity is raw input: re-grade it, and when your grade differs, show the Codex grade beside yours. The grade you assign is the "severity" that Steps 3-4 and the quote-the-line gate read; the quote-the-line gate may lower it, and the verdict reads the grade after that demotion.

### Step 2: Match findings

Two findings are a **consensus match** if BOTH conditions are met:
- Same scope (file + overlapping line range, OR same plan section), AND
- Related failure class (not necessarily identical -- e.g., Claude flags "operational readiness" on the same code where Codex flags "rollback safety")

When in doubt, classify as unique rather than false-consensus.

### Step 3: Classify and present

- **CONSENSUS**: Matched pair. Confidence = max(both) + 0.1 (capped at 1.0). Strongest signal.
- **CODEX-UNIQUE**: Implementation-level finding only Codex caught.
- **CLAUDE-UNIQUE**: Architecture/operations finding only Claude caught.
- **CONFLICT**: Same scope, opposite conclusions. Present both without resolution.

### Step 3b: Automatic Council conflict inquiry (SSOT-governed, material conflicts only)

Zero calls on consensus or unique findings. Run this step AUTOMATICALLY whenever Step 3 identifies a real `CONFLICT` (two opposite findings on the same scope) — never on a single unique finding, never on two consistent assessments, and never before both Phase 2b/2c initial artifacts are sealed and immutable. Never turn one guest into two reviewers or count a Council guest as a missing required reviewer (missing required reviews still block readiness).

Separate input rules across all three stages:
1. **Independent initial review (Phase 2b):** receives original `REVIEW_CONTENT` only, with zero cross-exposure between reviewers.
2. **Conflict inquiry (this step):** ALWAYS keep both reports local. Pass `--artifact <dispute.json>` with a neutral `question` and approved source facts in `findings`. Honor every privacy refusal.
   Use a new private directory for the file. `findings` must be a nonempty JSON array. Exclude reviewer text, report paths, reasoning and logs.
   For example, `{"question":"What limits retries?","findings":["The source sets max_retries = 3."]}`.
   Without `~/.claude/skills/council/`, skip the inquiry, leave the conflict visibly unresolved and go on.
   Invoke the SSOT-governed entrypoint under shared `GEARBOX_COUNCIL_BUDGET_TOKEN` (inherited from `/plan-harden` when nested so parent and child share one `max_initial_inquiries=1` cap and one follow-up cap):
   ```bash
   python3 ~/.claude/skills/council/scripts/policy_auto.py run-review-inquiry \
     --caller adversarial-review \
     --artifact <dispute.json> \
     --budget-token <shared-token> \
     --repo-root <repo-root>
   ```
   `policy_auto.py run-review-inquiry` checks canonical `model-routing.yaml` `council_auto_policy:`, validates the dispute file and builds the inquiry from its question and source facts, enforces trigger idempotency, egress/gitleaks/denylist/restricted-project guards, strict no-tool isolation, and shared budget caps, and logs metadata-only telemetry to `auto_events.ndjson`. Skip cleanly without crashing on egress or policy refusal (leave the conflict visibly unresolved). When `council_auto_policy` disables `adversarial-review` (or `enabled: false`), fall back to explicit user consent via `python3 ~/.claude/skills/council/scripts/council.py --caller adversarial-review --one-shot --budget-token <shared-token> --guest <guest> --approve-brief --payload-clearance NON_CONFIDENTIAL_OK --brief-file <cleared-brief-file>` (repeat `--guest` for up to 2 named guests; never `--build` or `--debate`). Require `"status": "ok"` and `"providers_called" >= 1` before accepting any proposed check — never treat a `"preview"` or failed/timed-out exit as evidence.
3. **Subsequent independent verification (Phase 3d):** keeps its full contract (`references/adversarial-review/plan-revision-and-verify-loop.md`: transcript-free prior-finding ID inventory with per-finding `RESOLVED`/`UNRESOLVED` verdicts and round-2 `DECISION PRIMER`) with zero Council inquiry transcript leakage.

Reproduce any proposed observation or check directly against the source before annotating either finding. Keep both original findings visible alongside the reproduced evidence; never overwrite or delete the initial findings. Report the conflict as unresolved on inconclusive results, unverified checks, egress/policy skip, or timeout/error. A vote cannot change severity, waive a blocker, or stamp readiness.

### Step 4: Unified verdict

`NEEDS ATTENTION` if any finding has synthesized severity (the final grade: the Step 1 grade after any quote-the-line demotion, never a Codex raw grade) >= HIGH and confidence >= 0.6. Otherwise `APPROVE`.

**When the brief states a blocking rule, that rule replaces the severity rule above.** A land or gate review brief may carry a `Blocking rule:` line, agreed with the owner BEFORE the review starts — for example "only a finding that breaks the plan's stated goal or invariant blocks". Then the verdict is `NEEDS ATTENTION` only for a HIGH or CRITICAL finding that meets that rule and that normal use, a data leak, data loss or a relevant attack can reach (owner decision). Every other finding keeps its severity label and goes under a `### Follow-up list (non-blocking)` heading, so nothing is dropped. Never widen the rule mid-review; a finding you think should block but does not meet the rule goes under a separate `### Owner calls` heading, prefixed `owner call:`, never into the plain follow-up list. With no `Blocking rule:` line, the severity rule above applies unchanged. A "known" or "accepted" list in a reviewer brief holds only items the owner accepted, each with the owner's words; ALWAYS leave your own deferrals out. NEVER record a gate as passed while a reviewer reports a HIGH or CRITICAL finding as blocking, until the owner says yes to that finding. (Both 2026-12-10: a deferral listed as "known" hid a real HIGH for two rounds.) Why: on the cloudflare-security-vendor land, an unscoped "find anything" review failed rounds 1-5, each on a new edge case in one mechanism; round 7, under a stated blocking rule, passed in one round (`_plans/cloudflare-security-vendor-2026-10-23/_evidence/land/adversarial-review-report*.md`).

**A behaviour that a written decision already permits does not block (owner).** An accepted ADR, or an earlier owner ruling quoted word for word, may permit exactly the behaviour that a finding describes. Then list the finding under `### Follow-up list (non-blocking)` with the file and the quoted line, and send no decision card. This applies under the severity rule and under any `Blocking rule:` line, so write this clause into each `Blocking rule:` line you write. It never covers a caller who reads data they have no right to, data loss, or a decision that only mentions the topic. Why: a plan stopped for a card on a router-off difference that the repo's access ADR permitted.

### Output format

```
## DUAL-MODEL ADVERSARIAL REVIEW

**Target**: [what was reviewed]
**Models**: Codex + Claude (Opus)
**Artifacts**: adversarial-review-{ts}-claude.md, adversarial-review-{ts}-codex.md

### Verdict: [NEEDS ATTENTION | APPROVE]
Blocking rule: [the brief's `Blocking rule:` line verbatim, or "default: severity >= HIGH, confidence >= 0.6"]

### Consensus Findings
[Both models independently identified -- highest confidence]

**[SEVERITY] -- [Title]** (Codex + Claude, confidence: X.XX)
Scope: [location]
Codex evidence: [brief]
Claude evidence: [brief]
Recommendation: [unified]

### Codex-Unique Findings
**[SEVERITY] -- [Title]** (Codex, confidence: X.XX)
Scope: [location]
[detail]

### Claude-Unique Findings
**[SEVERITY] -- [Title]** (Claude, confidence: X.XX)
Scope: [location]
[detail]

### Conflicts
[If any -- both original findings remain visible; attach reproduced evidence from an opted-in check or mark unresolved]

### Owner calls
[Only when the brief states a blocking rule: findings you think should block that do not meet it, each prefixed `owner call:`]

### Follow-up list (non-blocking)
[Only when the brief states a blocking rule: every other finding that does not meet it, with severity, source model and location]

### Top 3 Improvements
1. ...
2. ...
3. ...
```

### Single-model fallback format

When only one reviewer produced a usable artifact, replace the header and skip the unavailable model's sections. Use whichever of the two headers matches:

```
### ADVERSARIAL REVIEW (Claude-only -- Codex unavailable)

**Target**: [what was reviewed]
**Depth**: STANDARD | DEEP
**Lenses applied**: [list]
```

or

```
### ADVERSARIAL REVIEW (Codex-only -- Claude review unavailable)

**Target**: [what was reviewed]
**Depth**: STANDARD | DEEP
**Lenses applied**: [implementation-level exploitability]
```

Then emit findings in the same structure:

```
#### Findings

**[CRITICAL|HIGH|MEDIUM|LOW] -- [Short title]**
Lens: [which lens]
Scope: [file:lines or section/concept]
Evidence: [concrete evidence]
Impact: [what goes wrong]
Fix: [specific action]
Confidence: [0.0-1.0]

#### Top 3 Improvements
1. ...
2. ...
3. ...
```

Rules: report every finding you can support, at most 12; zero findings is a valid result. Every CRITICAL/HIGH needs deterministic evidence. No praise. No filler.

**Quote-the-line evidence gate (applies to BOTH the dual-model and single-model formats, at synthesis time):** a HIGH or CRITICAL finding must carry the verbatim motivating line (or verbatim quoted plan/document text) plus its location (`file:line` for code, section name for plans) in its Evidence field. A HIGH/CRITICAL finding whose evidence is only a paraphrase or a general claim is DEMOTED one severity level (CRITICAL→HIGH, HIGH→MEDIUM) with the note `(demoted: no verbatim evidence)` — never reported at full severity. (Source: everyinc/compound-engineering-plugin ce-code-review quote gate, 2026-07-09.)

**>>> MANDATORY: After presenting findings (dual or Claude-only), CONTINUE to Phase 3. Do NOT stop here. <<<**

---

## PHASE 3: Automatic Plan Revision

**Gate**: This phase runs ONLY if ALL conditions are met:
- `PLAN_DETECTED = true`
- Review ran in foreground (not `--background`)
- Review produced at least one finding

If the gate is not met, STOP. Do not mention Phase 3. Do not ask about plan revision.

**If the gate IS met, proceed AUTOMATICALLY. Do not ask the user for permission. The automatic flow is the entire point of this command.** No plan was detected in a code-diff-only review (the common path) — skip straight past this phase to the Rules section below.

**When the gate IS met**, `Read ~/.claude/references/adversarial-review/plan-revision-and-verify-loop.md` for the full Phase 3 procedure: 3a deep analysis, 3b producing the `[HARDENED]`-tagged revision, 3c applying it, 3d the default Codex verify loop (rounds 1-3, convergence gate, deadlock handling), and 3e the completion output block. Execute that file's steps in order; it is the complete phase body, not optional background reading.

## Rules

1. **Route decision is made in Phase 1 and is FINAL.** Do not try `adversarial-review` then fall back to `task`. Pick the right one upfront.
2. **`adversarial-review` = code diffs ONLY. `task` = everything else.** No exceptions.
3. **Phase 2a-2d ALWAYS run (unless `--synthesize` or `--background` modify the flow). Phase 3 ONLY if a plan was detected.** No exceptions.
4. **Never ask "would you like me to revise the plan?"** -- just do it. Automatic flow is the core value.
5. **Codex output is shown verbatim in the synthesis.** Do not summarize, filter, or editorialize the review output.
6. **Two models, strict scope boundaries.** Codex owns implementation-level exploitability. Claude owns architecture/intent/operations. Claude synthesizes both into unified findings. Neither does the other's job.
7. **If both models found zero issues**, note this as a confidence signal but do NOT invent changes. Add a brief annotation: `> Dual adversarial review (Codex + Claude Opus) found no material issues. Plan unchanged.`
8. **Anti-sycophancy.** Do not praise the plan during revision. Do not say "this is already well-structured." State what changed and why. Nothing else.
9. **The `[HARDENED]` tag is sacred.** Every plan change gets one with source attribution. Every tag gets a justification. This is the user's audit trail.
10. **Background mode skips synthesis and Phase 3.** Tell the user to run `--synthesize` after Codex completes.
11. **Independence enforced by isolation + artifacts.** Default path runs both reviewers in parallel in isolated sandboxes (Claude agent, background OS process for Codex); neither can observe the other during review. Each seals its own artifact; artifacts are the proof of independence. `--background` uses the legacy in-context Claude + background Codex path for the same reason (different sandbox shape, still isolated).
12. **Consensus amplifies.** Matched findings from both models get boosted confidence (+0.1, capped at 1.0).
13. **Attribution mandatory.** Every finding in the synthesis shows source model(s) and confidence.
14. **`--background` runs Claude review immediately; only Codex and synthesis are deferred.** Use `--synthesize` to complete.
15. **Prefer unique findings over false consensus.** When matching is ambiguous, classify as unique.
16. **Verify loop is default, not optional — and rounds 1–2 always run, round 3 is earned.**
    Use a fresh supervised review with the findings ledger for each round.
    Use the reviewer's convergence answer to decide whether to run round 3.
17. Keep every review read-only. Report deadlock after the third round.
18. Record each verdict, unresolved findings, and actions in the review log.
19. Use the supervisor for every Codex review. A transport failure supplies no verdict.
