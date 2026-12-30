# Opening Questions: Reviewers & Thinking Level (`/repo-review`)

## Contents
- [When this step runs](#when-this-step-runs)
- [Question 1 — Which models should review this repository?](#question-1--which-models-should-review-this-repository)
- [Question 2 — Which thinking level should all reviewers use?](#question-2--which-thinking-level-should-all-reviewers-use)
- [Confirmation & freeze](#confirmation--freeze)
- [Consecutive handoff after freeze](#consecutive-handoff-after-freeze)
- [Unattended / non-interactive runs](#unattended--non-interactive-runs)
- [Numbered-text fallback (Codex & plain terminals)](#numbered-text-fallback-codex--plain-terminals)

## When this step runs

Step 0 runs **before** Step 1 (`repo_inventory.py`), live research, or any review pass. Its first action is `scripts/review_run.py <repo> --preflight`: it asks nothing and prints, per provider, `allowed` or `refused` plus, for a refusal, the exact opt-in entry to add. Show a refusal before Question 1 and do not offer a refused provider.
Load the trusted model catalog from `scripts/review_models.py` (or drive the flow with `scripts/review_selection.py`), which performs zero billed inference and reads no credentials.

In interactive sessions, both Question 1 and Question 2 plus Confirmation are mandatory. Do not skip them, do not assume defaults silently, and do not start inventory or review until the user chooses `Start review`. These required choices take precedence over any generic client or mirror adaptation preference to avoid unnecessary questions or assume a safe default.

## Question 1 — Which models should review this repository?

Present three top-level choices (using native picker controls when available, or numbered plain text):

1. **Current model** — review with the current host session only.
2. **Choose models** — ordered multi-select from all selectable models across providers.
3. **All providers (N)** — expands into one policy-recommended model per eligible provider, showing the exact count `N` and model names up front.

Ordering and selection rules:
- Order providers with the **host provider first**, followed by the stable provider order (`anthropic`, `openai`, `google`, `zai`, then any additional providers alphabetically).
- Keep all other selectable models individually selectable in `Choose models`, including selecting more than one model from the same provider.
- Accept numbers or names (`canonical_model_id`, alias, display name, or `provider/model`), including a single non-host model.
- Preserve the user's exact custom order. Deduplicate repeated entries keeping the first occurrence.
- **Never** silently include the host session as a reviewer when the user selects non-host model(s).
- Re-prompt on any unknown, restricted, unavailable, ambiguous, out-of-range, or empty reply.

## Question 2 — Which thinking level should all reviewers use?

Ask for the thinking level. The user picks one shared level, one level per model, or **Max out**. Never apply a per-model level the user did not pick.

- Offer the **intersection** of supported native levels (`common_eligible_levels`) across all selected reviewers as the shared choices.
- **One level per model:** show each model's own levels (`review_models.model_levels`) and accept a comma-separated reply in reviewer order (for example `xhigh, persistent, xhigh`). Equal levels inside the intersection count as one shared level.
- **Max out (reply `m`):** put each model at its top level: `persistent` for an OpenAI model whose installed Codex client lists it, the top native level (for example `xhigh`) for the others. With a native picker, offer `Max out` as one of the choices and show the resulting level per model.
- **`persistent` is operator-elected:** valid only when the user picks it for a named Codex model whose live catalog lists it (also through Max out). It is never a shared level, never a default, and the Codex stream does not confirm it, so report the level as requested, not observed.
- A fixed-level model participates **only** at its proven fixed value (for example, `max`).
- If only one model is selected, show its supported native levels.
- For a **current-only** session with no known thinking-level control (`eligible_levels` empty), disclose that no control is known and preserve the current host settings (`Keep current session settings`).
- **Empty intersection:** if the selected models share no common native thinking level, show the affected models with their native levels and list compatible alternatives (compatible subsets or same-provider swaps), then ask for one level per model (or `m`). The reply `back` returns to Question 1. **Never** drop a model or lower effort automatically.
- **Fresh session notice:** if the chosen thinking level requires a fresh session (for example, changing the active host session's level), disclose this before confirmation.
- Reject `ultra`, `persistent` as a shared level or for a model whose client does not list it, and invalid replies, then re-prompt.

## Confirmation & freeze

Before starting any inventory or review work, display a confirmation summary containing:

1. **Order and count** — e.g. `claude-opus-5-5 · High -> gpt-6.2-astra · High -> gemini-4-neon · High` (`3 reviews in order`).
2. **Recipients** — exact destination provider, canonical model ID, client, account boundary, and native thinking level (or `Host settings`).
3. **Usage implications** — e.g. `Additional usage may be billed.` for external/multi-model reviews, plus any provider substitution from the policy recommendation.
4. **Missing capabilities** — unavailable, restricted, or unknown models/providers, unverified local-config access, offline timeouts, and excluded non-thinking modes.
5. **Fresh session notice** — whenever the chosen level requires a fresh session.

Offer exactly three confirmation actions:
- **1. Start review** — freeze the confirmed ordered list and hand it to `scripts/review_run.py`.
- **2. Change choices** — return to Question 1 to edit models and thinking level, then re-confirm.
- **3. Cancel** — stop the review immediately with no work performed.

Re-prompt on any invalid reply.

## Consecutive handoff after freeze

Once the user chooses `Start review`, `scripts/review_run.py` handles the frozen selection in order:
- **Current-only:** keeps the existing host-session path with no external CLI or policy requirements. From the CLI (`review_run.py`), confirming `1. Current model` or `--unattended` emits `status="host_handoff"` (`verdict_issued=false`, carrying `selection` with the confirmed thinking level and `fresh_session_required` flag) so the active host session proceeds directly to Steps 1–6; in-process callers pass `host_session`.
- **External or multi-model:** builds one version-bound evidence packet (measuring actual inventory and permitted check runs once) and executes only the frozen list consecutively. Mixed or multi-model runs never execute an in-process host callback; to include `current_session`, callers must supply `IsolatedHostSession(session_id, executable)` so the host reviewer runs in a fresh isolated subprocess over a read-only workspace with fixed arguments and an allowlisted environment (otherwise the host slot is refused fail-closed). Coordinator context and prior replies stay outside every reviewer's reach.
- **Rechecks and stop rules:** rechecks destination authorization and live catalog eligibility before each call (passing `catalog` without `catalog_provider` or `routing_path` is refused; `policy` reloads live from its trusted path) and validates the snapshot before each call, after each response, and before issuing the verdict. Snapshot drift marks results stale with no current verdict; individual failure continues with remaining approved models under partial status; an unconfirmed worker stop (timed-out worker, dispatch exception, or forced interrupt), cancellation, `SIGINT`, or exhausted quota stops the remaining queue while preserving earlier completed results and reporting every missing review; zero successful reviewers emits no verdict.

## Unattended / non-interactive runs

When no human interaction is possible (unattended or non-interactive runs), keep the original **current-only** review with host settings preserved, and explicitly disclose that default at the start of the output.

## Numbered-text fallback (Codex & plain terminals)

In runtimes without a native multi-select picker (including OpenAI Codex CLI and plain terminals), render Question 1, custom model selection, Question 2, and Confirmation as numbered plain text (as implemented by `scripts/review_selection.py`) and wait for the user's reply at each step. Do not bypass the questions because a native UI control is absent.
