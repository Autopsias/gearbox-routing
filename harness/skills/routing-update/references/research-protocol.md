# /routing-update research protocol — verify the landscape, never assert from memory

## Contents

- [Lane 1 — `/claude-api` skill (mandatory, first)](#lane-1--claude-api-skill-mandatory-first)
- [Lane 2 — external priors (parallel with lane 1)](#lane-2--external-priors-parallel-with-lane-1)
- [Binary-bump path (replaces lanes 1–2)](#binary-bump-path-replaces-lanes-12)
- [What "done researching" means](#what-done-researching-means)
- [Radar — dated watch items](#radar--dated-watch-items)

The house rule (user CLAUDE.md "Behavior" §1) applies with full force here: **every
capability, price, or availability claim that lands in the SSOT must be verified via a
tool at update time** — the SSOT's own `prices:` block says "VERIFIED via the /claude-api
skill — NOT from memory" and every future diff keeps that bar.

## Lane 1 — `/claude-api` skill (mandatory, first)

Invoke the `claude-api` skill. It is the authoritative source for:

- current model IDs + aliases (incl. what `claude` binary aliases like `best`/`opusplan` resolve to)
- per-model pricing ($/MTok in/out, intro pricing windows, batch/caching multipliers)
- deprecations + retirement dates
- effort/reasoning parameter availability per model (which models accept the dial, which
  tiers exist, adaptive-thinking semantics)

Every `prices:` diff and every "model X exists / is deprecated / accepts effort" claim in
the changeset cites this lane. If the skill's cached reference looks stale for the model in
question, chase the live doc via `mcp__ref` before writing the diff.

## Lane 2 — external priors (parallel with lane 1)

For a NEW model/tier where the SSOT needs quality-vs-cost placement, not just prices:

- `mcp__exa__web_search_exa` (or `mcp__exa__agent_run` for a genuinely new family) —
  benchmarks, practitioner reports, head-to-head evals.
- `mcp__perplexity-ask__perplexity_ask` — cross-check the same questions; disagreement
  between lanes is signal to keep digging, not to average.
- `mcp__ref__ref_search_documentation` / `ref_read_url` — Anthropic's effort doc, models
  overview, Claude Code model-config deltas.

Write findings to `evals/routing/external-priors-<topic>-<YYYY-MM>.md` (precedent:
`external-priors-vulcanbench-2026-07.md`) so the changeset can cite a stable artifact
instead of a chat transcript. External priors inform *placement hypotheses*; they do NOT
substitute for the calibration eval when the runbook's re-run triggers demand one — say so
in the changeset's Confidence section.

## Binary-bump path (replaces lanes 1–2)

Trigger: the `claude` binary version changed (effort honoring is binary-version-dependent
and unobservable post-hoc — it has flipped inert→live between adjacent versions before).

1. In `<your-org>/<your-eval-repo>`, run `python3 run_ladder.py run --run-name <name> --phase core36_anthropic --repeats 1 --core36 core36.json --provider anthropic --model sonnet --levels low medium high`
   (or substitute the target `--model`; for gateway providers `bedrock`/`openrouter`/`orca`,
   `python3 run_ladder.py probe-model --provider <provider> --model <model>` probes effort-dial
   support; costs real trials). The per-(model,effort) verdicts from that `run_ladder.py`
   run or probe in `model-eval` are the research output; vendor accepted scorecards into
   Gearbox at `evals/routing/modeval-bundle/` and verify offline with
   `python3 ~/.claude/skills/routing-update/scripts/read_modeval_bundle.py --dry-run`.
2. If the dial is inert anywhere it matters: that's the changeset content — document which
   pairs are inert on this binary, and propose whatever the SSOT should say about it. Do
   not silently keep effort pins the binary ignores.
3. No web research needed unless the bump ALSO shipped new models.

## What "done researching" means

You can fill in the changeset's per-diff evidence brackets with a concrete citation for
every value that changes — a `/claude-api` verification, a preflight verdict file, an
external-priors artifact, or a dated operator decision. A diff you can't cite isn't ready
to propose.

## Radar — dated watch items

Model-landscape changes that don't yet warrant a changeset diff, but that the next
research pass (Lane 1 or Lane 2, per trigger) should deliberately re-evaluate rather
than rediscover from scratch. Each entry: what it is, why it's not a diff yet, and what
would flip it into one. Remove an entry once it's been evaluated (converted to a diff,
or explicitly declined with a dated note in a changeset's Confidence section).

- *(RESOLVED 2026-08-23, v20 changeset — kept one cycle as precedent, then delete.)*
  **Opus effort-dial attenuation on the trivial canary** (added, v17):
  the 2.1.241 bump re-measured it, exactly as the flip condition asked. Trivial
  canary read opus INERT (0.956); a harder-prompt probe the same day (all four
  opus tiers, sonnet positive control, n=6/cell) read the dial LIVE at 2.44 with
  a monotonic staircase — the attenuation was Opus 5's adaptive-thinking
  engagement floor rising over a memorized prompt, not the dial dying.
  `preflight_check.py` is now two-stage (a trivial INERT re-probes with the hard
  prompt pair before a verdict is written; the status file records the deciding
  stage). Evidence: `harness/hard-probe-20260823/REPORT.json`, SSOT DECISION
  HISTORY v1.19.
- **Claude Code Fast mode pricing** (added, v17) — `/fast` runs Claude
  Opus 5 at $10/$50 per MTok (2× standard opus) for up to 2.5× output speed;
  research preview, Opus 5/4.8 only, first-party API only. Not a `prices:` row —
  it is an interactive operator toggle, not a dispatchable routing rung. Flip to
  a diff if fast mode becomes dispatchable per-subagent/session config, or the
  operator uses `/fast` routinely enough that $/outcome math should price it.
- **Advisor tool beta** (`advisor-tool-2026-03-01`, fetched from platform.claude.com
  docs 2026-07-10) — executor+advisor model pairing inside ONE Messages request.
  Advisor tokens are billed at the advisor model's own rate via `usage.iterations[]`
  (not the executor's rate) — a genuinely different cost shape than a separate advisor
  dispatch. NOT available on Bedrock/GCP/Vertex/Foundry — Anthropic-API-only. Relevant
  to any API-side project this harness's routing touches (e.g. a private
  pipeline), NOT to Claude Code sessions themselves (Claude Code doesn't call the raw
  Messages API this way). Watch for: GA / non-beta header, Bedrock/GCP parity, or a
  first API-side project in this harness's scope that could use it — any of those is
  reason to open a changeset diff.
- **GPT-5.6 ultra measured cost** (added, v1.5) — only MODELED
  estimates of ultra's cost multiplier exist (~2–4×, techsy.io; 4 parallel
  subagents by default per openai.com). The SSOT bans ultra-by-default on the
  Codex lane partly on this uncertainty. Flip to a diff if a measured figure,
  a real-world blowup report, or an OpenAI-published multiplier lands.
- **ChatGPT-plan quota shape** (added, codex-lane spot-check) — is
  the rolling 5-hour window a SHARED pool across gpt-5.6 tiers, or a per-model
  allowance? Secondary sources report distinct msgs/5h per tier (implying
  per-model), but no OpenAI-owned page confirming it was loadable. The SSOT's
  `codex_peer.lane.degradation.quota_exhausted` rung assumes a shared pool
  (degrade to NO-CODEX, not to another tier). Flip to a diff if OpenAI
  publishes the quota shape, or if an in-session `/status` observation shows
  per-model counters draining independently.
- **gpt-5.3-codex / gpt-5.5-codex manifest discrepancy** (added,
  v1.5) — absent from the live codex-rs models.json despite blog claims of
  Feb-2027 support. Legacy *-codex shutdown is 2026-07-23. Re-check on the
  next manifest pull. **MOOT since 2026-08-13 (SSOT v16):** the lane is 5.6-ONLY,
  gpt-5.5 is retired and its degradation rung is gone — nothing here can matter now.
- **Managed agents (multi-agent sessions) beta** (`managed-agents-2026-04-01`, fetched
  from platform.claude.com docs 2026-07-10) — hosted coordinator/roster sessions, cap
  20 roster agents, 25 concurrent threads, delegation depth 1 (no sub-delegation from a
  roster agent). Relevant only if `/plan-execute` or similar dispatch sessions ever move
  from local subagent dispatch to hosted managed-agent infra — not applicable to the
  current local-dispatch shape. Watch for: GA, depth-1 limit lifted, or an explicit
  proposal to move plan-execute dispatch to hosted infra — any of those is reason to
  open a changeset diff.
- **zai lane — glm-5.4 open ends** (added, v46; all probed that day, see
  `evals/routing/external-priors-glm54-2026-11.md`): the opus slot moved to glm-5.4
  with NO external quality measurement (DeepSWE has no 5.4 row) and no API price
  (vendor: API "coming soon"; the lane is quota-billed meanwhile). Four flip
  conditions, each its own diff: (1) DeepSWE publishes a 5.4 row → re-judge the zai
  task-class map with data (the runbook's New-model-GA eval); (2) z.ai ships
  glm-5.4-flash → revisit the sonnet slot (currently pinned to glm-5.3-flash only
  because no 5.4-flash exists); (3) the 5.4 API price publishes → restore a real
  $-figure to the GLM tree's quota note (the "~1/16 flash-vs-5.3" number was
  dropped at v46 as 5.4-unpublishable); (4) glm-5.3-flashx enters the Coding Plan
  (today 429 "not included") → a candidate flash successor needing its own quality
  reading before any move. Also re-check the vendor "marathon thinking" caveat
  against our own session data at the next /routing-retro.
- **GLM tree session effort — re-probe on every Claude Code binary bump** (added
  2026-11-27, v47; `evals/routing/external-priors-glm54-2026-11.md` §5): on 2.1.332
  the per-model settings dial cannot give a glm-5.4 session `max` (it sends `high`
  from `max`, `xhigh` from `xhigh`), so `~/.claude-glm` sets
  `CLAUDE_CODE_EFFORT_LEVEL=max`, which also overrides every agent's own `effort:`
  pin. Flip to a diff if a later binary honours `max` in the dial: the env var
  could then be dropped and the `low` rung for mechanical work would return. Also
  open from the same pass: whether a `/skill` turn lowers the level (2 observations,
  one session), and what reset the dial to `{}` at 17:13 UTC.
