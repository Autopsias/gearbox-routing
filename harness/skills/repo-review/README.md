# repo-review

This review tests the intended user's main task and a failure case when safe.
It scores seven dimensions and retains all five engineering checks, including agent readiness and evaluations.
Users choose one model, a custom ordered list, or one recommended model per available provider, plus one shared thinking level, one level per model, or "max out" (each model at its top level), before inventory or review starts.
Delivers a candid **Good / Bad / Ugly** readout and prioritized action plan without editing
the target repository.

## Contents

- `SKILL.md` — 7-step read-only review workflow (Step 0 opening questions through Step 6 handoff).
- `references/opening-questions.md` — mandatory Step 0 questionnaire, shared thinking-level intersection, per-model levels and max out, confirmation/freeze, and numbered-text fallback.
- `references/model-selection.md` — fail-closed catalog discovery, local CLI capability rules, and offline fallback contract.
- `references/review-evidence.md` — version-bound read-only evidence packet, nested project coverage, truncation reporting, and destination authorization.
- `references/plan-handoff.md` — finding verification, deduplication, private handoff JSON schema, and revalidation for `/plan-builder`.
- `references/review-rubric.md` — scoring definitions, evidence tiers (`E0`–`E3`), ways-of-working
  checks, agentic-harness checks, and eval-quality rubric.
- `references/modern-llm-practices.md` — frontier coding-model fit guide (unhobbling,
  effort/thinking-level discipline, prefix-cache friendliness, delegation economics, and
  live-research query templates).
- `scripts/repo_inventory.py` — stdlib-only Python scanner that deterministically inventories
  nested manifests and lockfiles, agentic files, byte/line/token budgets, symlinks, broken relative links, CI,
  and eval/test surfaces without executing target-repo code.
- `scripts/review_run.py` — stdlib-only consecutive isolated review runner wiring `review_models.py`,
  `review_selection.py`, `review_packet.py`, and `review_clients.py`.
- `scripts/review_findings.py` — stdlib-only findings verifier, report synthesizer, and read-only
  `plan-inputs` revalidator.
- `scripts/test_repo_inventory.py`, `scripts/test_review_*.py` — deterministic unit and installation tests.

## Usage

`install.sh` installs this skill into `<home>/skills/repo-review/` across Claude Code,
OpenAI Codex CLI, and Google Antigravity (and works in Claude-compatible profiles via `CLAUDE_CONFIG_DIR`),
including basic installations without `/plan-builder`.

Run the deterministic inventory or consecutive review entry standalone against any repository:

```bash
python3 <home>/skills/repo-review/scripts/repo_inventory.py /path/to/repo --format json
python3 <home>/skills/repo-review/scripts/repo_inventory.py /path/to/repo --format markdown
python3 <home>/skills/repo-review/scripts/review_run.py /path/to/repo --format json
```
