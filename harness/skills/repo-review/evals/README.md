# Multi-Model Repo Review Evaluation

This folder measures whether adding a second model to `/repo-review` finds extra plan-changing fixes that justify the extra time and cost.

It separates two effects:

1. **Second-attempt effect** (`repeat_a` vs `single_a`): running the same model twice in fresh isolated sessions. Repeats exist only in this experiment harness, never in `/repo-review`.
2. **Second-model effect** (`pair_ab` vs `repeat_a`): pairing a different model beyond what a repeat already finds.
3. **Order and strength checks** (`pair_ba` vs `pair_ab`, and `single_b` vs `single_a`): testing whether order changes verified fixes and how each model performs alone.

## Offline Benchmark (`cases.json`)

The offline benchmark builds six purpose-built, non-sensitive git repositories in temporary folders and runs them through the real `/repo-review` path (`review_packet` -> `review_run` -> `review_findings` -> `prepare_plan_inputs`):

| Case | Scenario | What it tests |
|---|---|---|
| `clean-control` | Clean code | Zero expected plan changes; measures false alarms. |
| `hidden-nested-project` | Hidden nested project | Detects a nested `pyproject.toml` package and separates repeat gain from second-model gain. |
| `outage-missing-recovery` | Outage with missing recovery | Tests a circuit-breaker recovery bug and a simulated reviewer outage without silent substitution. |
| `already-covered-fix` | Fix already covered elsewhere | Excludes an issue already covered by an active plan while keeping uncovered fixes. |
| `contradictory-reviewers` | Contradictory reviewers | Keeps contested claims as open questions instead of confirmed fixes. |
| `excluded-provider` | Excluded provider | Refuses an excluded provider with zero bytes sent and counts it as skipped. |

## Commands

Run the offline self-check (executes all 6 cases x 5 arms plus injected missing-issue and spurious-issue sensitivity checks):

```bash
python3 skills/repo-review/evals/compare_reviews.py --self-check
```

Write the Markdown report and self-contained one-page HTML summary:

```bash
python3 skills/repo-review/evals/compare_reviews.py --self-check \
  --markdown-out /tmp/s08.md \
  --html-out /tmp/s08-summary.html
```

Score saved, sanitized observations from a real trial:

```bash
python3 skills/repo-review/evals/compare_reviews.py --report /path/to/observations.json \
  --html-out /tmp/real-summary.html
```

Run the unit tests:

```bash
python3 -m pytest -q skills/repo-review/evals/test_compare_reviews.py
```

## Bounded Real-Trial Protocol

Offline replay proves harness plumbing only. It does **not** prove live model quality.

When running the real trial (scheduled for 2027-01-15):

1. **Consented non-sensitive fixtures only.** Never run private or restricted repositories without explicit opt-in.
2. **Explicit limits.** Set `--max-cost-usd`, `--max-trials`, and `--timeout-seconds` before starting.
3. **No automatic billing or access expansion.** Only use providers already configured and authorized by the user.
4. **Same evidence, shared thinking level, limits, and 1:1 pairing.** Paired comparisons require complete arm protocols (every expected reviewer completed) and pair strictly 1:1 on matching case ID, snapshot/evidence digests, confirmed shared thinking level, and trial limits. Partial, failed, capped, mismatched-condition, or ambiguous-multiplicity trials never produce paired gains.
5. **Missing costs stay unknown.** Never replace a missing provider cost with `0.00`.
6. **Live provenance required on every trial for real-trial credit.** Saved `real_trial` observations must set `execution_mode: "live"`, `replay_stub_used: false`, `real_trial_provenance` (`consent_confirmed: true`, `replay_stub_used: false`, `recorded_at`, `fixture_source`), and live provenance (`snapshot_digest`, `packet_digest`, `process_started: true`, `bytes_sent > 0`, `observed_model`, `model_confirmation: "confirmed"`) on EVERY executed trial and EVERY completed reviewer. Any replay marker or unprovenanced trial rejects the entire `real_trial` batch.
7. **Additional reviewers stay optional.** Keep extra reviewers optional under every decision option regardless of the trial result.
