---
name: test-orchestrate
description: "Analyzes test failures and dispatches parallel general-purpose agents (unit, API, database, E2E test failure categories) to fix them. Use when you say 'fix tests', 'tests are failing', 'test orchestrator', or need strategic test failure analysis. For the full commit->push->PR->CI-green chain, use /ship-tail instead (which calls this internally as its test-fix step)."
argument-hint: "[test_scope] [--run-first] [--coverage] [--fast] [--strategic] [--research] [--force-escalate] [--no-chain] [--intent=<block>] [--api-only] [--database-only] [--vitest-only] [--pytest-only] [--playwright-only] [--only-category=<unit|integration|e2e|acceptance>] [--fix-single-type]"
allowed-tools: ["Task", "Bash", "Grep", "Read", "LS", "Glob", "Skill", "TaskCreate", "TaskUpdate", "TaskList", "TaskGet"]
disable-model-invocation: false
---

# Test Orchestration Command (v2.0)

Execute this test orchestration procedure for: "$ARGUMENTS"

## TASKLIST INTEGRATION (MANDATORY)

**Instructions:** Read `~/.claude/references/test-orchestrate/tasklist-patterns.md` and follow all steps.

---

## PROGRESS CHECKLIST (copy-paste to track position)

```
[ ] STEP 0    Mode detection + auto-escalation + depth protection
[ ] STEP 0.6  Type-level mode detection (--fix-single-type)
[ ] STEP 1    Parse arguments
[ ] STEP 2    Discover cached test results
[ ] STEP 2.5  Test framework intelligence (save markers — MUST)
[ ] STEP 2.6  Discover project context (once)
[ ] STEP 3    Decision logic + early exit
[ ] STEP 4    Run fresh tests (if needed)
[ ] STEP 5    Read test result files
[ ] STEP 5.5  Analysis phase
[ ] STEP 6    Enhanced failure categorization
[ ] STEP 7    Strategic mode (if triggered)
[ ] STEP 7.5-7.6  Conflict detection & test file safety
[ ] STEP 8    Parallel agent dispatch
[ ] STEP 9    Validate fixes
[ ] STEP 10   Intelligent chain invocation
[ ] STEP 11   Report summary
```

---

## ORCHESTRATOR GUARD RAILS

### PROHIBITED (NEVER do directly):
- Direct edits to test files
- Direct edits to source files
- pytest --fix or similar
- git add / git commit
- pip install / uv add
- Modifying test configuration

### ALLOWED (delegation only):
- Task(subagent_type="general-purpose", model="sonnet", ...) — unit, API, database, E2E (with Playwright trace/screenshot inspection), and type-error fixes
- Task(subagent_type="general-purpose", model="haiku", ...) — import-error resolution (mechanical)
- Task(subagent_type="general-purpose", model="opus", ...) — read-only Five-Whys strategic analysis (no code edits)
- Read-only bash commands for analysis
- Grep/Glob/Read for investigation

**WHY:** Ensures expert handling by specialists, prevents conflicts, maintains audit trail.

---

## STEP 0: MODE DETECTION + AUTO-ESCALATION + DEPTH PROTECTION

### 0a. Depth Protection (prevent infinite loops)

```bash
echo "SLASH_DEPTH=${SLASH_DEPTH:-0}"
```

If SLASH_DEPTH >= 3: Report and EXIT immediately.
Otherwise: `SLASH_DEPTH="${SLASH_DEPTH:-0}"; (( SLASH_DEPTH += 1 )); export SLASH_DEPTH`

### 0b. Parse Strategic Flags

Check "$ARGUMENTS" for: `--strategic`, `--research`, `--force-escalate`
If ANY present -> STRATEGIC_MODE=true

### 0c. Auto-Escalation Detection

```bash
printf 'TEST_FIX_COUNT='; git log --oneline -20 | grep -iE "fix.*(test|spec|jest|pytest|vitest)" | wc -l | tr -d ' '
```

If TEST_FIX_COUNT >= 3: Auto-escalate to STRATEGIC_MODE=true

### 0d. Mode Decision

| Condition | Mode |
|-----------|------|
| --strategic OR --research OR --force-escalate | STRATEGIC |
| TEST_FIX_COUNT >= 3 | STRATEGIC (auto-escalated) |
| Otherwise | TACTICAL (default) |

Report the mode: "Operating in [TACTICAL/STRATEGIC] mode."

### 0e. Local Route Resolution & Check Order (`[choose-02:test-diagnosis:claude]`)

This step applies only where `~/.claude/scripts/skill_routes.py` exists. Before running checks or dispatching fixers, resolve `test-diagnosis` through `scripts/skill_routes.py` (`resolve_route`, `select_allowed_checks`, `run_test_workflow`; policy in `references/skill-routes.json`, rules in `references/skill-routing.md`):
- Reserve once per `(task_id, action_id, evidence_revision)` via `ReservationLedger` before executing; a repeated event records `skipped` and does not repeat the run.
- Share parent time, usage, and retry limits via `ExecutionBudget`; NEVER retry an uncertain side effect.
- Run checks in resolved order: deterministic failures run `narrow_repro` first; divergent results on the same revision permit bounded `flake-detective` investigation; shared changes widen testing (`widened_suite`); `required_suite` and policy required checks ALWAYS run.
- Diagnosis NEVER auto-shifts to commit, publication, or model escalation (keep `--no-chain` default for diagnosis unless the caller explicitly requests chaining).
- Record `requested`, `selected`, `executed`, `skipped`, `failed`, and `verified` as distinct outcomes, and compare independent read-only failure-report checks (collection/import vs runtime assertion) via `compare_failure_report_orders` without reordering dependent checks or sending data elsewhere.

---

## STEP 0.5: Ralph Loop Mode Detection

For unattended runs use `/loop` or `/epic-dev --auto`.

---

## STEP 0.6: Type-Level Mode Detection (--fix-single-type)

**If `--fix-single-type` is present:** Read `~/.claude/references/test-orchestrate/troubleshooting.md` for type-level mode execution, then EXIT after fixing one type.

**Otherwise:** Proceed to STEP 1 (all-types mode).

---

## STEP 1: Parse Arguments

Check "$ARGUMENTS" for these flags:
- `--run-first` = Ignore cached results, run fresh tests
- `--pytest-only` = Focus on pytest (backend) only
- `--vitest-only` = Focus on Vitest (frontend) only
- `--playwright-only` = Focus on Playwright (E2E) only
- `--coverage` = Include coverage analysis
- `--fast` = Skip slow tests
- `--no-chain` = Disable chain invocation after fixes
- `--only-category=<category>` = Target specific test category
- `--intent=<block>` = the change's INTENT (what it was meant to do, incl. deliberate
  choices), passed by the ship-tail / Cluster C. Forward it VERBATIM into every fixer-agent
  prompt's `## Change intent` heading so fixers classify deliberate-choice (`intent_touched:
  true` → ask-user) vs mistake (auto-fix). See `references/test-orchestrate/agent-dispatch-rules.md`
  and `~/.claude/references/shared/intent-into-review.md`.

**Intent-into-review engagement (deterministic log).** Emit exactly one of:
```bash
if [[ "$ARGUMENTS" =~ "--intent=" ]]; then
    echo "[intent-into-review] intent_block=present source=cluster-c-fixer findings_classified=${N:-0}"
else
    echo "[intent-into-review] intent_block=absent source=cluster-c-fixer"
fi
```
A post-run `grep -c '\[intent-into-review\] intent_block=present'` over this output proves
the intent path engaged (count>0); count==0 with an intent supplied means the wiring is a no-op.

**Parse --only-category for targeted test execution:**
```bash
if [[ "$ARGUMENTS" =~ "--only-category="([a-zA-Z]+) ]]; then
    TARGET_CATEGORY="${BASH_REMATCH[1]}"
    echo "Targeting only '$TARGET_CATEGORY' tests"
fi
```

Valid categories: `unit`, `integration`, `e2e`, `acceptance`, `api`, `database`

---

## STEP 2: Discover Cached Test Results

Run these commands ONE AT A TIME:

**2a. Project info:**
```bash
git branch --show-current > /tmp/to-branch-$$.txt
IFS= read -r BRANCH < /tmp/to-branch-$$.txt
rm -f /tmp/to-branch-$$.txt
echo "Project: ${PWD##*/} | Branch: $BRANCH | Root: $PWD"
```

**2b. Check if pytest results exist:**
```bash
test -f "test-results/pytest/junit.xml" && echo "PYTEST_EXISTS=yes" || echo "PYTEST_EXISTS=no"
```

**2c. If pytest results exist, get stats:**
```bash
python3 -c 'import os, sys, time; print(f"PYTEST_AGE={int(time.time() - os.path.getmtime(sys.argv[1]))}s")' test-results/pytest/junit.xml
```
```bash
printf 'PYTEST_TESTS='; grep -o 'tests="[0-9]*"' test-results/pytest/junit.xml | head -1 | grep -o '[0-9]*'
```
```bash
printf 'PYTEST_FAILURES='; grep -o 'failures="[0-9]*"' test-results/pytest/junit.xml | head -1 | grep -o '[0-9]*'
```

**2d. Check Vitest results:**
```bash
test -f "test-results/vitest/results.json" && echo "VITEST_EXISTS=yes" || echo "VITEST_EXISTS=no"
```

**2e. Check Playwright results:**
```bash
if test -f "test-results/playwright/results.json"; then
    echo "PLAYWRIGHT_EXISTS=yes"
    echo "PLAYWRIGHT_LOCATION=test-results/playwright/results.json"
elif test -f "apps/web/test-results/playwright/results.json"; then
    echo "PLAYWRIGHT_EXISTS=yes"
    echo "PLAYWRIGHT_LOCATION=apps/web/test-results/playwright/results.json"
elif test -f "apps/web/.playwright/results.json"; then
    echo "PLAYWRIGHT_EXISTS=yes"
    echo "PLAYWRIGHT_LOCATION=apps/web/.playwright/results.json"
else
    echo "PLAYWRIGHT_EXISTS=no"
fi
```

---

## STEP 2.5: Test Framework Intelligence

Detect test framework configuration:

```bash
grep -A 20 "\[tool.pytest" pyproject.toml 2>/dev/null | head -25 || echo "No pytest config in pyproject.toml"
```
```bash
grep -rh "pytest.mark\." tests/ 2>/dev/null | sed 's/.*@pytest.mark.\([a-zA-Z_]*\).*/\1/' | sort -u | head -10
```
```bash
grep -l "@pytest.mark.slow" tests/**/*.py 2>/dev/null | wc -l | xargs echo "Slow tests:"
```

**MUST: Save detected markers and configuration for agent context — skipping this silently degrades agent fix quality.**

---

## STEP 2.6: Discover Project Context (once, shared with every agent)

```bash
PROJECT_CONTEXT=""
[ -f "CLAUDE.md" ] && PROJECT_CONTEXT="Read CLAUDE.md for project conventions. "
[ -d ".claude/rules" ] && PROJECT_CONTEXT+="Check .claude/rules/ for patterns. "
PROJECT_TYPE=""
[ -f "pyproject.toml" ] && PROJECT_TYPE="python"
[ -f "package.json" ] && PROJECT_TYPE="${PROJECT_TYPE:+$PROJECT_TYPE+}node"
SHARED_CONTEXT="$PROJECT_CONTEXT"

echo "PROJECT_TYPE=$PROJECT_TYPE"
echo "VALIDATION_CMD=${VALIDATION_CMD:-pnpm prepush}"
echo "TEST_FRAMEWORK=${TEST_FRAMEWORK:-pytest}"
```

Pass `$SHARED_CONTEXT` to every agent prompt, so no agent has to rediscover the framework.

---

## STEP 3: Decision Logic + Early Exit

| Condition | Action |
|-----------|--------|
| `--run-first` flag present | Go to STEP 4 (run fresh tests) |
| PYTEST_EXISTS=yes AND AGE < 900s AND FAILURES > 0 | Go to STEP 5 (read results) |
| PYTEST_EXISTS=yes AND AGE < 900s AND FAILURES = 0 | **EARLY EXIT** (see below) |
| PYTEST_EXISTS=no OR AGE >= 900s | Go to STEP 4 (run fresh tests) |

### EARLY EXIT OPTIMIZATION (Token Savings: ~80%)

If ALL tests are passing from cached results: report "All tests passing", output JSON summary, go to STEP 10 or EXIT if --no-chain.

**DO NOT** run discovery, dispatch agents, run strategic analysis, or generate documentation if no failures.

---

## STEP 4: Run Fresh Tests (if needed)

**4a. Run pytest:**
```bash
mkdir -p test-results/pytest && cd apps/api && uv run pytest -v --tb=short --junitxml=../../test-results/pytest/junit.xml 2>&1 | tail -40
```

**4b. Run Vitest (if config exists):**
```bash
test -f "apps/web/vitest.config.ts" && mkdir -p test-results/vitest && cd apps/web && npx vitest run --reporter=json --outputFile=../../test-results/vitest/results.json 2>&1 | tail -25
```

**4c. Run Playwright (if config exists):**
```bash
if test -f "playwright.config.ts"; then
    mkdir -p test-results/playwright && npx playwright test --reporter=json 2>&1 | tee test-results/playwright/results.json | tail -25
elif test -f "apps/web/playwright.config.ts"; then
    mkdir -p apps/web/test-results/playwright && cd apps/web && npx playwright test --reporter=json 2>&1 | tee test-results/playwright/results.json | tail -25
fi
```

**4d. If --coverage flag present:**
```bash
mkdir -p test-results/pytest && cd apps/api && uv run pytest --cov=app --cov-report=xml:../../test-results/pytest/coverage.xml --cov-report=term-missing 2>&1 | tail -30
```

---

## STEP 5: Read Test Result Files

Use the Read tool:

**For pytest:** `Read(file_path="test-results/pytest/junit.xml")`
- Look for `<testcase>` with `<failure>` or `<error>` children
- Extract: test name, classname (file path), failure message, **full stack trace**

**For Vitest:** `Read(file_path="test-results/vitest/results.json")`
- Look for `"status": "failed"` entries

**For Playwright:** `Read(file_path="${PLAYWRIGHT_LOCATION}")`
- Look for specs where `"ok": false` or `"status": "unexpected"`

---

## STEP 5.5: ANALYSIS PHASE

**Instructions:** Read `~/.claude/references/test-orchestrate/failure-categorization.md` and follow the Analysis Phase section (test isolation, flakiness detection, coverage analysis).

---

## STEP 6: Enhanced Failure Categorization

**Instructions:** Read `~/.claude/references/test-orchestrate/failure-categorization.md` and follow all regex-based categorization rules and prioritization steps.

---

## STEP 7: STRATEGIC MODE (if triggered)

**Instructions:** Read `~/.claude/references/test-orchestrate/strategic-mode.md` and follow all steps.

If TACTICAL mode, skip to STEP 7.5.

---

## STEP 7.5-7.6: Conflict Detection & Test File Safety

**Instructions:** Read `~/.claude/references/test-orchestrate/agent-dispatch-rules.md` and follow the conflict detection and test file modification safety sections.

---

## STEP 8: PARALLEL AGENT DISPATCH

### Launch all agents in one response with multiple Task calls, so they run concurrently.

**Instructions:** Read `~/.claude/references/test-orchestrate/agent-dispatch-rules.md` and follow the enhanced agent context template, dispatch examples, and model strategy.

---

## STEP 9: Validate Fixes

After agents complete:

```bash
cd apps/api && uv run pytest -v --tb=short --junitxml=../../test-results/pytest/junit.xml 2>&1 | tail -40
```

Check results:
- If ALL tests pass -> Go to STEP 10
- If SOME tests still fail -> Report remaining failures, suggest --strategic

---

## STEP 10: INTELLIGENT CHAIN INVOCATION

**Instructions:** Read `~/.claude/references/test-orchestrate/troubleshooting.md` for chain invocation rules (depth check, --no-chain, chain action).

---

## STEP 11: Report Summary

Emit a `findings-contract/v1` report (see the Findings output section below and
`~/.claude/references/shared/findings-contract.md`). Compute `decision`:
any unresolved blocking/error -> FAIL; else any `ask-user` -> CONCERNS; else PASS
(only once every auto-fix is `status: fixed` and `post_fix_verified: true`).

Alongside the report, include:
- Mode: TACTICAL or STRATEGIC
- Initial failure count by type
- Agents dispatched with priorities
- Strategic insights (if applicable)
- Current `decision` (PASS/CONCERNS/FAIL) and pass/fail status
- Coverage status (if --coverage)
- Chain invocation result
- Remaining issues and recommendations

---

## Quick Reference

| Command | Effect |
|---------|--------|
| `/test-orchestrate` | Use cached results if fresh (<15 min) |
| `/test-orchestrate --run-first` | Run tests fresh, ignore cache |
| `/test-orchestrate --pytest-only` | Only pytest failures |
| `/test-orchestrate --strategic` | Force strategic mode (research + analysis) |
| `/test-orchestrate --coverage` | Include coverage analysis |
| `/test-orchestrate --no-chain` | Don't auto-invoke /commit-orchestrate |

## VS Code Integration

pytest.ini must have: `addopts = --junitxml=test-results/pytest/junit.xml`

Then: Run tests in VS Code -> `/test-orchestrate` reads cached results -> Fixes applied

---

## Agent Quick Reference

| Failure Pattern | Agent | Model | JSON Output |
|-----------------|-------|-------|-------------|
| Assertions, mocks, fixtures (unit tests) | general-purpose (unit tests) | sonnet | Required |
| HTTP, API contracts, endpoints (API tests) | general-purpose (API tests) | sonnet | Required |
| Database, SQL, connections (database tests) | general-purpose (database tests) | sonnet | Required |
| Selectors, timeouts, E2E (inspect Playwright traces/screenshots) | general-purpose (E2E tests) | sonnet | Required |
| Type annotations, mypy (type errors) | general-purpose (type errors) | sonnet | Required |
| Imports, modules, paths (import resolution) | general-purpose (import errors) | haiku | Required |
| Strategic analysis (read-only Five Whys, no code edits) | general-purpose (strategic analysis) | opus | Required |
| Documentation | general-purpose (docs) | haiku | Required |

## Findings output: the Uniform Findings Contract

**This orchestrator emits the shared Uniform Findings Contract.**
Read `~/.claude/references/shared/findings-contract.md` — it is the single,
canonical findings envelope (action `no-op | auto-fix | ask-user` + severity
`error | warning | info` + the finding-vs-suggestion split + lifecycle fields), and it
maps to epic-dev's PASS/CONCERNS/FAIL gate. This supersedes the old flat
`fixed|partial|failed` status.

**Orchestrator report (what `/test-orchestrate` returns):** a `findings-contract/v1`
report with `source: "test-orchestrate"` and a computed `decision` (PASS only when every
auto-fix is `status: fixed` AND `post_fix_verified: true`):

```json
{
  "schema": "findings-contract/v1",
  "source": "test-orchestrate",
  "decision": "PASS|CONCERNS|FAIL",
  "post_fix_verified": true,
  "findings": [
    {"id": "r1", "severity": "error", "file": "tests/test_auth.py", "line": 42,
     "description": "Mock contract mismatch — assertion never exercises real service.",
     "action": "auto-fix", "suggestion": "Use mock_factories.py SearchResponse factory.",
     "status": "fixed", "blocking": false, "source": "agent",
     "evidence": "junit.xml testcase test_search_contract", "intent_touched": false,
     "post_fix_verified": true}
  ],
  "summary": "Fixed mock configuration and assertion order"
}
```

**Fixer agents** may still return the legacy distilled status
(`{"status": "fixed|partial|failed", "tests_fixed": N, "files_modified": [...], "summary": "..."}`);
the orchestrator runs each through the contract's **legacy adapter** (see the contract doc)
before rolling up the `decision`. A missing `action`/`status` is treated as `ask-user`+blocking,
never auto-fix. New agents SHOULD emit the canonical envelope directly.

**DO NOT return:** Full file contents, verbose explanations, step-by-step execution logs.
This reduces token usage by 80-90% per agent response.

---

EXECUTE NOW. Start with Step 0a (depth check).
