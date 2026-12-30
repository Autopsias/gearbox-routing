# Plan Spec Schema (Aurora edition)

The build script expects a JSON file with this shape. All fields without "(optional)" are required.

The Aurora edition introduces **dual-layer authoring**: each item and session can carry both a *human-readable* layer (plain English, prominent on screen) and an *agent-readable* layer (technical spec, collapsed by default but always in the DOM for any Claude that opens the file). Every new field is optional; old specs continue to build identically except for the visual refresh.

## Contents

- [Field reference](#field-reference)
  - [Top-level](#top-level)
  - [Items — the dual-layer surface](#items--the-dual-layer-surface)
  - [Prior-art decision](#prior-art-decision-item-level--mandatory-one-of-two-shapes-2026-08-12)
  - [Sessions — same dual-layer pattern](#sessions--same-dual-layer-pattern)
  - [Schema v8 — route at dispatch](#schema-v8--example-dispatch-plan-2026-09-29)
  - [Model + reasoning rubric](#model--reasoning-rubric--steer-by-session-kind)
  - [Codex rubric](#codex-rubric--the-gpt-56--lane-dual-harness-56-only-since-2026-08-13)
  - [GLM (zai) resolution](#glm-zai-resolution--the-claude-glm-tree-v121-2026-08-30)
  - [Build-time advisories](#build-time-advisories-on-a-plans-own-text-2026-08-21)
  - [LLM review level by task class](#llm-review-level-by-task-class-s10-rv-02--steering-never-silent-auto-fill)
  - [Closing acceptance review](#closing-acceptance-review-acceptance_review-optional--the-plan-level-gate)
  - [Changelog — relation to ADR-027](#changelog--relation-to-adr-027)
  - [Review sizing](#review-sizing)
  - [Parallel groups](#parallel-groups--the-frozen-contract-and-what-the-builder-does-about-it)
  - [Session / item IDs, Statuses, Authoring guidance, Infographics](#session--item-ids-validated-p10)

```json
{
  "title": "Q4 Product Launch Plan",
  "subtitle": "Get the v3.0 release across the line",
  "meta": "(optional) 12 sessions · 28 items · 4 phases",
  "categories": [
    {
      "key": "engineering",
      "label": "Engineering",
      "description": "(optional) one-line context shown in the section header"
    }
  ],
  "items": [
    {
      "id": "eng-01",
      "title": "Spike: validate auth migration approach",
      "category": "engineering",

      "human_summary": "(optional, RECOMMENDED) one or two plain-English sentences about what this is and why it matters in real-world terms. Rendered prominent + readable.",
      "deliverable":   "(optional, RECOMMENDED) one sentence describing the concrete outcome — 'When done, X exists / Y is verifiable.' Rendered as a highlighted callout.",
      "why":           "(optional) one sentence on the underlying problem this solves. Rendered as italic 'Why:' line.",

      "description":  "(optional, agent layer) longer technical description. Surfaced inside the collapsible agent-spec, not in the human layer.",
      "agent_instructions": [
        "(optional, agent layer) numbered bullets describing concrete dev steps Claude should take",
        "or a single string if a paragraph is enough"
      ],
      "schema": {
        "lang":    "json",
        "code":    "{ \"field\": \"...\", \"...\": \"...\" }",
        "caption": "(optional) one-line caption shown below the block"
      },
      "mockup": {
        "svg":     "<svg viewBox='0 0 200 100'>...</svg>",
        "caption": "(optional) caption"
      },
      "code": {
        "lang": "ts",
        "code": "interface InviteRequest { ... }"
      },

      "owner":   "(optional) Person or team",
      "target":  "(optional) Target date e.g. 2026-06-15 or 'end of Q3'",
      "touches": "(optional) Files / areas affected. Surfaced inside the agent-spec.",
      "priority": "P0",
      "effort":   "M",
      "updated":  "(optional) ISO date, defaults to today",

      "tweak_likelihood": "(optional) 'high' | 'medium' | 'low' — how likely this item's call gets revisited (schema choice, judgment call). Items carrying this field surface in a 'Decision hotspots' section above the Session Plan, sorted high->low. Omit if the item isn't a notable judgment call.",
      "alternatives": [
        "(optional, requires tweak_likelihood) the roads not taken — short strings, rendered under the item in the hotspots section"
      ],

      "prior_art": {
        "decision": "adopt | adapt | build",
        "source":   "what the one-question research pass found (a tool/library name + URL, or a citation that nothing credible exists)",
        "note":     "(required when decision=build AND a credible alternative surfaced) why build won anyway"
      }
      /* MUTUALLY EXCLUSIVE with research_status below — see 'Prior-art decision' */
    }
  ],
  "sessions": [
    {
      "id":      "s01",
      "title":   "Auth migration spike",
      "model":   "Sonnet",
      "effort":  "~2h",
      "reasoning": "medium",

      "human_summary": "(optional, RECOMMENDED) one or two sentences in plain English about what this session achieves. Rendered in serif at 18px — the most prominent text on the card.",
      "deliverable":   "(optional, RECOMMENDED) one sentence: what concretely exists at session end. Rendered as a highlighted callout.",
      "why_model":     "(optional) Rationale for the model choice",
      "peer_triggers": [],
      "agent_instructions": [
        "(optional, agent layer) any extra notes that should go INSIDE the agent-spec but outside the prompt body itself. Most plans won't need this."
      ],

      "items":  ["eng-01", "eng-02"],
      "prompt": "Run the auth migration spike. Prototype the new flow; don't ship.\n\n(Write only the TASK BODY. build_plan.py wraps it with item scope, a pointer to the per-session context bundle, and the closeout contract — don't include closeout instructions yourself.)",
      "updated": "(optional) ISO date",

      "dispatch": {
        "subagent_type": null,
        "parallel_group": null,
        "depends_on": [],
        "requires_human_checkpoint": false,
        "max_retries": 0
      },
      "verify": {
        "gates": ["llm-review-low"],
        "on_fail": "rework",
        "max_rework": 2
      }
    }
  ],
  "infographic": {
    "type":      "phase-journey",
    "title":     "From <em>v2.5</em> to <em>v3.0 production</em>",
    "eyebrow":   "(optional) Plan Achievement · Visual Story",
    "narrative": "(optional, always asked) the goal beyond the goal: WHY this plan exists and what should change after it lands; one acceptance criterion carries that after-landing measurement with its due date",

    "phases": [
      {"num": 1, "name": "Foundation", "tagline": "auth + observability", "items": ["eng-01", "eng-02"]}
    ],
    "anchor_now":  {"name": "v2.5 brittle", "tagline": "no auth · gap-y observability"},
    "anchor_goal": {"name": "v3.0 ready",   "tagline": "auth · observable · documented"}

    /* see infographic-templates.md for the maturity-ladder / hub-spoke /
       before-after / pillars / custom field shapes */
  }
}
```

## Field reference

### Top-level

- **`title`** (string, required) — Plan title in the page header `<h1>` and `<title>`.
- **`subtitle`** (string, optional) — Short tagline shown in the header meta line.
- **`owner_request`** (string, optional; no `plan_schema_version` bump) — Verbatim opening request from the owner. Capture explicitly during the interview when approved owner text exists; omit when no approved owner text exists. When present (alongside `infographic.narrative` / top-level `narrative` or `out_of_scope`), `build_plan.py` prepends `## Plan goal & owner words (verbatim)` to every `sessions/<sid>.context.md` (scrubbing closeout/fence markers without marking owner text untrusted, preserving up to 4000 chars, noting that later owner-approved plan decisions take precedence on conflict, and pointing to `../spec.json` whenever truncated or scrubbed). After editing top-level `owner_request`, `infographic.narrative`, or `out_of_scope`, run `build_plan.py --rebuild` (with `--preserve-state` on already-executed plans) to regenerate `sessions/*.context.md`.
- **`prototypes`** (array of objects; 2026-12-30) — what was tried before the build. Keys, statuses and the method: `~/.claude/references/prototyping.md` → "The record". The first build of a new plan at `plan_schema_version` 9 is refused when the list is empty, or when an item changes a screen (`mockup`, or a `touches` path that ends in `.tsx`, `.jsx`, `.vue`, `.svelte`, `.css`, `.scss` or `.html`) and no record has kind `screen`; a `skipped` record with its reason answers both. A rebuild or a change of a running plan only warns. A malformed record is a validation error in every build. The builder shows the list in PLAN.html and in every `sessions/<sid>.context.md`. A session saves its finished record as `_evidence/prototypes/<id>.json`, which wins over the entry here. Check: `scripts/prototypes.py check <plan-dir>`.
- **`meta`** (string, optional) — Custom meta line. Defaults to `"N sessions · M items"`.
- **`categories`** (array, required) — At least one category. Items must reference one.
- **`items`** (array, required) — Action items. Unique IDs. Categories must exist.
- **`sessions`** (array, required) — Sessions in execution order. Items referenced must exist.
- **`infographic`** (object, required) — One of the 5 plan-achievement template specs (`phase-journey`, `maturity-ladder`, `hub-spoke`, `before-after`, `pillars`) or `custom`.
- **`notify_on_halt`** (object, optional) — Opt-in halt-notification hook. Shape: `{"command": "<string>"}`. When `/plan-execute` sets the halt flag, it runs this command once (best-effort, `shell=False`, ~10s timeout) with env vars `PLAN_DIR`, `PLAN_TITLE`, `HALT_SESSION`, `HALT_REASON`. Failures are swallowed and logged as `notify_failed` in `run.ndjson`; success logs `notify_sent`. The command is your own project script (like a git hook) — e.g. one that posts to Slack, sends a desktop notification, or pings a webhook. Carried into `manifest.json` as immutable dispatch config. (No webhook variant yet — deferred to v2 to keep the network/SSRF surface out.)
- **`out_of_scope`** (array of strings, optional; 2026-08-01, wayfinder-derived) — work consciously ruled beyond this plan. Rendered as a static "Out of scope" dashboard section and carried into `manifest.json`. The rule that gives it teeth: an entry here **never graduates into a session** — it returns only as a fresh plan if the goal is redrawn. The closing acceptance review reads it to check nothing ruled out got built anyway, and accumulated closeout `deviations` are judged against it.
- **`open_questions`** (array of strings, optional; 2026-08-01) — the fog register: decisions the interview surfaced but could not state sharply enough to resolve or assign to a decision session. Each entry should name the question plus what would sharpen it (e.g. "Which auth provider? — sharpens after the s02 spike"). Rendered as a static "Open decisions" dashboard section and carried into `manifest.json`, where plan-harden's `decision-debt` lint cross-checks it against session prompts. Prefer an explicit decision session over an entry here whenever the question can already be stated precisely — this list is for what genuinely can't be sharpened yet, not a parking lot for avoidable ambiguity.
- **`land_blocking_rule`** (string, optional; 2026-12-09) — the numbered conditions that may fail the **land** review gates (`llm-review-*`, `cross-family-review-*` in the land re-gate). Land is not a session, so a session's `verify.blocking_rule` never reaches it, and without this key any HIGH finding fails the land. Carried into `manifest.json`; `review_context.land_rule` hands it to the land gates as `PLAN_EXECUTE_BLOCKING_RULE`. Default wording: `1. a fault this plan's change introduces breaks the plan's goal or an owner invariant`. Measured cost without it: fail-closed-guards-2026-12-08, 4 land rounds, more than 10 hours.
- **`plan_size_reason`** (string, optional; 2026-12-23) — why a NEW plan with more than 12 work sessions must be delivered in one piece. Without it the build refuses such a plan: nothing reaches main before the last session is done, so build one plan per group and link them with `depends_on_plans`. Integration sessions do not count. A rebuild of an existing plan is not checked. Carried into `manifest.json`.
- **`serial_reason`** (string, optional; 2026-08-12, PL-03) — a general note on why this plan is a **chain**. It silences the pure-chain warning (see "Parallel groups" below), but on the first build of a schema v9 plan it does not answer a link: `dispatch.depends_why` does. Non-empty or omitted (a blank string is refused). Carried into `manifest.json` for plan-harden's parallelization lint.
- **`plan_schema_version`** (integer, optional; **a NEW spec should declare `plan_schema_version: 9`** (9 = 8 plus a required `decision_brief.owner_call` on a BLOCKED closeout), which also requires `task_class` on every session and `touches` on every item — see "Schema v8" below) — the spec's own opt-in. Build-time requirements key off it, each deliberately unenforced when it is absent so that specs written before the feature existed (and the live plans `plan_mutate` re-validates on every add/amend/retire) keep validating exactly as they did: the mandatory per-item **prior-art decision** at `>= 4` (`PRIOR_ART_MIN_SCHEMA`), the **parallel-group contract** at `>= 3` (`PARALLEL_CONTRACT_MIN_SCHEMA`), and the "Schema v8" rules at `8`. It also picks the stamp `gen_manifest` writes on the OUTPUT manifest: a fresh build stamps the declared version when the spec declares 8 or 9, and any other spec stamps 7. `--preserve-state` keeps the prior manifest's stamp and refuses a rebuild across the v8 boundary. A spec above 9 is refused.
- **`spec_ref`** (object, optional; 2026-11-20) — `{"path": "<SPEC.md, relative to the repository root>", "plan": "P<n>"}`: which plan line of an endeavour's SPEC.md this plan is. With it, the build warns (never refuses) on a requirement of that plan line that no item covers, an item `covers` id that SPEC.md does not define or marks WITHDRAWN, a linked epic id (`E01-FR-1`) missing either its `SPEC.md` registration (with canonical link and `[L<n>]` citation) or its linked `prd-epic-*.md` definition, and a missing file or an unlisted plan. Without it no coverage check runs. A malformed value is a validation error. Carried into `manifest.json` when present. Contract: `skills/spec-builder/references/contract.md` section 7.
- **`research_env`** (object, **written by the builder — never authored by hand**; RS-06) — the build-time research-environment record. `build_plan.build()` stamps it onto `spec.json` (and `gen_manifest` copies it into `manifest.json`) whenever *any* item carries a `research_status`, so the machine's own account of the environment sits beside the author's prose instead of the skip record being purely hand-written. Shape: `{available, signals[], sources[], method, probed_at}` — `signals` names each capability found (`mcp:exa`, `builtin:WebSearch`), `sources` names each config file actually read, `method` restates the probe's limits verbatim. Absent from a spec that makes no skip claim, which is every plan built before 2026-08-13 — that is what keeps `plan_mutate`'s "manifest.json == `gen_manifest(spec.json)`" check passing on existing plans. `gen_manifest` READS it off the spec and never re-probes, so regenerating a manifest on another machine reproduces the same bytes.
- **`notify_on_complete`** (object, optional) — Symmetric companion to `notify_on_halt` for unattended (`--auto`) runs. Shape: `{"command": "<string>"}`. Fires ONCE when `/plan-execute` reports the plan complete (idempotent via a `complete_notified` run-state flag), same safety envelope (`shell=False`, ~10s, swallowed failures), with env vars `PLAN_DIR`, `PLAN_TITLE`, `PLAN_STATUS=complete`. The "you can stop watching now" ping — point it at a Slack/desktop/webhook script.
- **`explainer`** (object, optional; 2026-08-24, eli5-derived) — renders "The plan, explained": a picture-first section that tells a newcomer what the plan does and where it stands. Content rules come from the eli5 skill (`../eli5/SKILL.md` → "Rules for the page"); validation + render live in `scripts/explainer.py`. The section's live half — step status colors, the "You are here" badge, and the "Where we are" paragraph — is repainted in the browser on every load from the sessions' `data-status`, exactly like the status card, so `/plan-execute` never writes it and it can never go stale. Shape:
  - **`chain`** (array, required, 2–5 steps) — the causal chain. Each step: `label` (short name), `caption` (one plain sentence: what this step changes), `sessions` (list of session ids this step covers — unknown ids are a build error; a session in no step only draws an advisory warning), optional `unlocks` (one plain sentence: what becomes possible when the step is done — this is the causal link the "Where we are" text quotes). More than 5 steps warns: merge until each step carries a cause the next one needs.
  - **`analogy`** (object, optional) — `text` plus **required** `breaks` (where the analogy stops being true). A half-analogy without `breaks` is refused — one unqualified analogy is the main way explainers plant lasting wrong ideas.
  - **`terms`** (array, optional) — `{name, definition}` pairs. Keep to ~3: define a term only where the reader cannot follow the chain without it.
  - **`recap`** (string, optional) — one-line recap of the whole chain; closes the section and ends the all-steps-done "Where we are" text.
- **`hardening`** (object, optional; 2026-11-29 — stamped by `/plan-harden` via `build_plan.py --stamp-hardening`) — drives the top-of-page readiness banner in `PLAN.html` (`<section id="hardening-banner" data-hardening-state="...">`) and is copied into `manifest.json`. Shape:
  - **`timestamp`** (string, required) — ISO-8601 UTC timestamp of the hardening run.
  - **`blockers_remaining`** (non-negative int, required) — count of unresolved 🔴 plan-killers.
  - **`recommend_exit_now`** (bool, required) — `true` only when `blockers_remaining == 0` (refused if `true` with `blockers_remaining > 0`).
  - **`mode`** (string, optional) — `"full" | "quick" | "codex"`.
  - **`hardenings_applied`** (non-negative int, optional) — count of applied hardenings.
  - **`verify_outcome`** (string, optional) — e.g. `"approved@r2"`, `"converged@r2"`, `"deadlock@r3"`.
  - **`spec_sha256`** (64-char hex string, optional) — canonical SHA-256 of `spec.json` excluding `"hardening"`. When `spec.json` is edited after hardening, the mismatch flips the banner from `ready` (green) to `stale` (amber).
  - *Fallback:* When `spec.json` omits `hardening`, `build_plan.py` checks for a sibling `PLAN-HARDEN-SUMMARY.md` and parses its `Hand-off envelope` (`blockers_remaining` + `recommend_exit_now`) so older hardened plans still render their status on `--rebuild`. If neither exists, the banner renders `unhardened` ("Not yet hardened").
- **`target_repos`** (array of strings, optional; 2026-11-30) — Additional repositories this plan touches beyond its home repository. Non-empty list of non-empty trimmed repo-reference strings (no duplicates, no `/` or surrounding whitespace); emitted independently into `manifest.json` only when declared so existing manifests stay byte-identical. Repository references use the shared canonical repo-identity rule: case-insensitive basename of the canonical primary repository root plus the optional `aliases` map in `~/.gearbox-state/plan-board/config.json`. The scheduler blocks an unknown target. If a target name matches multiple checkouts, a ready plan needs one explicit checkout. The approved specification and manifest must agree on the session, exact writable root and file. The scheduler retains conflicts against all matching checkouts. Otherwise it reports `ambiguous_target_repo`. Editing `target_repos` changes `hardening.spec_sha256`, so an already-hardened plan turns stale until re-stamped (`build_plan.py --rebuild --stamp-hardening`) or re-hardened (`/plan-harden`).
- **`depends_on_plans`** (array of strings, optional; 2026-11-30) — Plans that must reach `CLOSED` before this plan can be scheduled. Non-empty list of non-empty trimmed identifiers (no duplicates, no surrounding whitespace, no empty components or extra `/` separators) in either bare `<slug>` form (resolved uniquely across discovered plans, preferring the same canonical primary repository root) or repo-qualified `<repo>/<slug>` form; emitted independently into `manifest.json` only when declared. For a qualified `<repo>/<slug>` entry, the scheduler resolves `<repo>` (via case-insensitive basename + `~/.gearbox-state/plan-board/config.json` aliases) to **EXACTLY ONE** discovered repository *before* slug lookup, and blocks with an ambiguity or missing-dependency diagnostic on unresolved or ambiguous repo names even if only one repository contains `<slug>`. `build_plan.py` (with optional `--roots` matching `plan-board`) rejects bare self-references and qualified `<repo>/<slug>` self-references when `<repo>` resolves uniquely to the output's canonical primary repository root (leaving unresolved or ambiguous repo references for the scheduler's diagnostic). Editing `depends_on_plans` changes `hardening.spec_sha256`, requiring `--stamp-hardening` or re-hardening if the plan was already hardened.

### Items — the dual-layer surface

**Human layer (prominent on screen):**
- **`id`** (string, required) — Unique. Convention: `cat-prefix-NN` (e.g., `eng-01`, `qw-01`). Lowercase.
- **`title`** (string, required)
- **`category`** (string, required) — Must match a `categories[].key`.
- **`covers`** (array of strings, optional; 2026-11-20) — the SPEC.md requirement ids this item delivers, each matching `^[A-Z][A-Z0-9]*(?:-[A-Z][A-Z0-9]*)*-?\d+$` (e.g. `["R1", "FR-3", "E01-FR-1"]`). Carried into `manifest.json` whenever present; checked against SPEC.md (and linked `prd-epic-*.md` files when canonical links are present) only when the spec has a `spec_ref`. See `spec_ref` under Top-level.
- **`human_summary`** (string, optional, *recommended*) — One or two plain-English sentences. Rendered above the deliverable callout at 14.5px. This is what the human reader sees when scanning the plan.
- **`deliverable`** (string, optional, *recommended*) — Concrete outcome. Rendered as a green-tinted callout with eyebrow label "When done". Makes progress legible at a glance.
- **`why`** (string, optional) — One sentence on the underlying problem. Rendered as italic "Why:" line.
- **`priority`** (`"P0"|"P1"|"P2"|"P3"`) — Defaults to `"P3"`. Drives chip color.
- **`effort`** (`"S"|"M"|"L"|"XL"`) — Defaults to `"M"`. Free-form chip text accepted.
- **`owner`** (string, optional)
- **`target`** (string, optional) — ISO date or relative ("end of Q3").
- **`updated`** (string, optional) — ISO date string. Defaults to today.

**Agent layer (collapsed by default, always in DOM):**
- **`description`** (string, optional) — Longer technical description. Surfaced inside the agent-spec details block, not in the prominent area.
- **`agent_instructions`** (array of string OR single string, optional) — Concrete dev steps for Claude. Rendered as an ordered list inside the agent-spec.
- **`schema`** (string OR object, optional) — Code block. Object form: `{lang, code, caption}`. Shown in a dark inline `code-block` inside the agent-spec.
- **`mockup`** (string OR object, optional) — Visual mockup. Forms accepted:
  - String starting with `<svg`: rendered as inline SVG.
  - String otherwise: rendered as ASCII / plaintext mockup in a `<pre>`.
  - Object: `{svg|img|ascii, caption, alt}`.
- **`code`** (string OR object, optional) — Code excerpt (different from schema). Same form as `schema`.
- **`touches`** lists the files the item writes. Every item requires it from schema version 8 onward. Input accepts an array of paths or a comma-separated string. Validation stores nonempty arrays as comma-separated strings. Use `[]` for an item that writes nothing. It stays an empty array. The dashboard shows the paths in the agent specification or, when there are no other agent fields, in the metadata row.

**Decision hotspots (optional, item-level):**
- **`tweak_likelihood`** (`"high"` | `"medium"` | `"low"`, optional) — Flags an item as a judgment call likely to be revisited (a schema choice, an ambiguous tradeoff). Any item carrying this field is pulled into a static "Decision hotspots" section rendered above the Session Plan, sorted high→low, so the reader sees the plan's riskiest calls before the execution order. Omit entirely for routine items — the section itself disappears from the build when no item uses the field.
- **`alternatives`** (array of strings, optional) — The roads not taken for that decision. Rendered under the item's `why`/description in the hotspots section. Only meaningful alongside `tweak_likelihood`.

#### Prior-art decision (item-level — MANDATORY, one of two shapes)

<!-- RS-01/RS-02, example-upgrade-plan-2026-08-12 s09 -->

The interview's prior-art pass (see `SKILL.md` → "Prior-art pass") asks one bounded
research question per item — does a proven solution already cover this scope? — and
records an explicit decision. **The decision itself is not optional**: every item
must carry EITHER `prior_art` (a real decision with a source) OR `research_status:
"skipped"` (an honest degrade, e.g. no research MCP tier was reachable). What's
optional is only which of the two shapes — `validate_spec` (`build_plan.py`) refuses
to build a spec where an item has neither, so a builder can no longer omit the
research step silently while build and harden stay green.

- **`prior_art`** (object, one of two mandatory shapes) — `{decision, source, note}`:
  - **`decision`** (`"adopt"|"adapt"|"build"`, required) — `adopt`: an existing
    tool/library covers the scope as-is, use it. `adapt`: an existing solution covers
    most of it; note what still needs custom work. `build`: nothing credible covers
    it, or nothing found actually fits.
  - **`source`** (string, required, non-empty) — what the one-question research pass
    found: a tool/library name + URL for `adopt`/`adapt`, or a citation/note that
    nothing credible turned up for a clean `build`. **A `build` decision with an
    empty `source` is a build-time error** — "we didn't look" is not a decision.
  - **`note`** (string, optional at build time — not `validate_spec`-enforced) —
    free text. **Required in spirit whenever `decision: "build"` and a credible
    alternative DID surface** — state why build won anyway. This is what the P8
    interview step means by "a build decision where credible prior art surfaced
    requires a stated reason"; `build_plan.py` cannot itself judge whether an
    alternative "surfaced" (that's a research outcome, not a schema shape), so the
    real enforcement is `/plan-harden`'s Fork B prior-art challenge (RS-02): it
    re-researches every `build` item adversarially and surfaces any credible
    alternative it finds as a decision card, `note` or not — an empty `note` on a
    real alternative gets caught there, one layer later, not at build time. An item
    with `note` set on a `build` decision is
    additionally pulled into the "Decision hotspots" section (above), even without
    `tweak_likelihood` — a build call made despite a known alternative is inherently
    a judgment call worth surfacing.
  - Rendered inside the item's agent-spec as a "Prior art" block, always in the DOM
    (see "Why the Operating Manual matters" — the agent layer, not the human layer).
- **`research_status`** (string, one of two mandatory shapes) — two legal values:
  - **`"skipped"`** — the author chose not to run the pass. Pairs with
    **`research_reason`** (string, required, non-empty) — why (the item is too small
    to be worth the question, the answer is already known, etc.). This is the
    explicit "skipped-with-notice" path: it must never be indistinguishable from a
    silently omitted `prior_art`. Rendered inside the agent-spec as a
    "Prior art — research skipped" note.
  - **`"unavailable"`** *(RS-06)* — **the research tooling was not there.**
    This is the ONE claim the builder adjudicates instead of accepting: at build time
    `validate_spec` runs `probe_research_tools()` and **refuses the spec** if that probe
    can see research capability configured in this environment, naming exactly what it
    found. `research_reason` is OPTIONAL here — the system supplies the reason. Rendered
    as "Prior art — no research tools found in the checked configuration".
    The probe records configuration only. When `CODEX_THREAD_ID` is set, it checks
    `$CODEX_HOME/config.toml` (default `~/.codex/config.toml`) for `web_search` and
    enabled research server names. Local Codex enables web search by default.
    An unreadable configuration cannot establish absence. In other sessions the
    probe checks Claude user and project server names and built-in tool denials.
    Neither probe establishes actual access, project trust, or a successful lookup.
    Check the session's tools directly. If a configured tool fails, record the
    failure as the reason for `"skipped"`. Avoid `"unavailable"` for that case.
    **No version gate, and none is needed:** `"unavailable"` was an illegal value before
    this change, so no spec that has ever built can carry it — every new refusal fires
    only on specs that could not previously build at all. Measured across all 713
    `spec.json` files under all 31 `_plans/` trees on disk: zero verdict changes, zero
    `gen_manifest`-consistency changes.
- Mutually exclusive in practice (a build-time error covers the omit-both case;
  supplying both is not itself rejected, but author one, not both).

### Sessions — same dual-layer pattern

**Human layer:**
- **`id`** (string, required) — Convention: `sNN` (e.g., `s01`).
- **`title`** (string, required)
- **`model`** (`"Haiku"|"Sonnet"|"Opus"|"Fable"` — or a Codex token `"gpt-6.2-sol"|"gpt-5.6-terra"|"gpt-5.6-luna"`, required below `plan_schema_version` 8; at v8 an optional override — see "Schema v8" below) — Drives the model chip color (teal / blue / amber / violet — Codex tokens all share one slate "Codex" color). Free-form tolerant at render time: any value gets a chip, but only these seven tokens have a dedicated color (unknown names fall back to Sonnet's) — and `build_plan.py` warns at build time when a value won't normalize to a dispatchable token (fable/opus/sonnet/haiku/gpt-6.2-sol/gpt-5.6-terra/gpt-5.6-luna), since `/plan-execute` would then omit `model` and the subagent inherits the orchestrator's model. A session pinned to a Codex token dispatches under `/plan-execute --harness codex` (Codex CLI) instead of the Cowork picker — see "Codex rubric" below for the model-per-kind map.
- **`effort`** (string, optional) — Free-form **size / wall-clock** estimate, e.g. `"S"`, `"~2h"`, `"half day"`. This is *time weight*, NOT cognitive depth — for depth use `reasoning`.
- **`reasoning`** (`"low"|"medium"|"high"|"xhigh"|"max"`, optional) — **Cognitive-effort tier**, orthogonal to `effort`. Renders as a `◐`-prefixed chip (grey / blue / amber / orange / pink) and is carried into `manifest.json` so the runner can size the dispatched model's thinking budget. Signals how much thinking depth the session needs: mechanical → `low`; standard build → `low` (SSOT v38 — the escalation ladder climbs it to `medium`, then `high`, on failure); coding / agentic / integration → `high` (**the coding/agentic default — on Sonnet, `xhigh` is a dead rung on our own calibration run (a small accuracy gain for materially higher cost); from `high`, escalate MODEL, not effort**); ambiguous design tradeoffs / deep reasoning → `Fable` at `low`; reserve `max` for open-ended or irreversible calls (never on Opus — see the rubric). `xhigh`/`extra` are synonyms; `Haiku` (5.5) takes the dial, but pair it with `low` — medium measured no better on real tasks and is slower.
- **`human_summary`** (string, optional, *strongly recommended*) — One or two sentences in plain English about what this session achieves. Rendered in serif at 18px — the most prominent text on the card. The human reader reads this first.
- **`deliverable`** (string, optional, *recommended*) — Concrete outcome at session end. Rendered as a green callout.
- **`why_model`** (string, optional; at v8 required with an override, refused without one) — One sentence rationale for the model choice. Rendered as italic line.
- **`peer_triggers`** (array of `"architecture_decision"|"irreversible_change"|"security_sensitive"`, optional) — **Structured second-model-review gate.** Declares that this session does work matching one or more `codex_peer` triggers (SSOT `codex_peer.triggers`). When non-empty, the session MUST carry an `adversarial-review` entry in `verify.gates` (or mention `/adversarial-review` in its `prompt`) — the §4.0 model-lint promotes a missing gate here from advisory to a 🔴 **plan-killer** (the one deterministic model-lint flag that can block). This is the structured successor to the old keyword-heuristic `codex-trigger-no-gate` scan: declare the trigger explicitly and the gate is enforced, instead of guessing from title text. **`security_sensitive` also refuses a build class:** at plan_schema_version 8+, a session that declares it with `task_class` `mechanical`, `standard_build` or `agentic_build` and no model override is refused at build time: use `deep_reasoning` (the routing file's home for security-sensitive work) or `linchpin`, or keep the build class with an explicit model/reasoning pair and a `why_model`. Omit (or `[]`) for sessions that don't touch architecture/irreversibility/security — the keyword scan still runs as a soft 🟡 "you may have forgotten to declare this" net. Carried into `manifest.json`. (Distinct from `task_class` below — the model-routing class, which became a real optional session field at s06.)
- **`acceptance_review`** (bool, optional; 2026-07-26) — marks THE closing plan-level acceptance-review session. At most one per plan. Full contract + the authoring template: "Closing acceptance review" below.
- **`escalation`** (bool, optional; ESC-02, 2026-08-13, `plan_schema_version` 6+) — the per-session opt-OUT of the upward rework climb. Default (omitted) is **on**: when this session's verify gate fails twice at the SAME normalised root cause, the next re-dispatch runs one rung UP the SSOT's ladder (`sonnet@high → opus@high → opus@xhigh`, then it stops; opus@xhigh is the v1.20 escalation-only rung, and SSOT v39 withdrew the automatic fable rungs above it). Set `false` to pin the session to its authored model however often it fails — appropriate when the session is deliberately calibrating a specific cell, or when a bigger model would change what is being measured. Only `false` is emitted into `manifest.json`, so a spec that omits it produces a byte-identical manifest. `true` is the default and writing it changes nothing; a non-bool (including the string `"false"`, which is truthy) is a **build error**, not a surprise at the third rework. A session that declares `model` but no `reasoning` never escalates either, whatever this field says — an unset effort is not a ladder rung, so there is no rung above it to name; `/plan-execute` says so on stderr the first time such a session would have climbed.

- **`routing_experiment`** (object, optional; 2026-08-13, `plan_schema_version` 6+) — tags this session as belonging to a named routing canary, so the routing outcome ledger can separate its records from the general population instead of averaging a deliberate experiment into the baseline. Shape: `{"kind": "<experiment family, e.g. effort_canary>", "proposal_id": "<the proposal this session tests>"}`. Both keys are REQUIRED when the block is present (an untagged canary record is indistinguishable from an ordinary one, which defeats the point) and any other key is refused. Carried into `manifest.json` verbatim, and ONLY when declared — the ledger reads it back from there and never re-derives it.

- **`task_class`** (string, optional; s06 EXE-01) — the session's model-routing class (`mechanical|standard_build|agentic_build|deep_reasoning|linchpin`, per the SSOT `task_classes:` vocabulary). Consumed by `/plan-execute`'s `executor_policy` enforcement: under a codex-focused dial (`active_provider: openai`), ONLY a session whose `task_class` is opted into the SSOT's `executor_policy.executor_for` may auto-dispatch to Codex; unset/unknown FAILS CLOSED to Claude execution, and `linchpin` (or any irreversible session — `peer_triggers: [irreversible_change]` / `dispatch.guards_irreversible`) is permanently barred from unsupervised Codex execution. Normalized to lowercase and carried into `manifest.json` (empty string when unset). **Required at `plan_schema_version` 8.**

#### Schema v8 — route at dispatch *(2026-09-29)*

From `plan_schema_version: 8` the author names the kind of work and `/plan-execute begin`
picks the model and effort for it. Authority:
`../plan-execute/references/route-at-dispatch-contract.md`. The rules live in
`scripts/route_at_dispatch_build.py`; a spec below 8 builds exactly as before.

- **`task_class` is required** and must be one of the five classes. `model` is not required.
- **`model` + `reasoning` are an override pair.** Set both or neither; the error names the
  session and the missing field.
- **An override needs `why_model`.** A `why_model` with no override is refused too.
- **No below-floor override on a risky session.** On a session with `peer_triggers` or
  `task_class: linchpin`, an override that ranks lower than the class default on the
  provider's escalation ladder (`resolve_route.below_floor`: tier first, then effort) is
  refused (e.g. `Opus`@`medium` on a linchpin, whose default is `opus@high`, or `Sonnet`@`high`
  on a `deep_reasoning` session, whose default is `opus@medium`). The rank uses the
  override's own provider. A cross-provider override, or a model no provider names, skips
  the check.
- **No fork sessions.** `dispatch.subagent_type: "fork"` is refused: a fork always runs the
  orchestrator's model, so no resolved or authored model can reach it. Below v8 it stays a warning.
- **`verify.locked`** (below) is available from v8 onward.
- **Every item carries `touches`**. Compare validated paths when checking a saved plan. See the input and output formats under [Items](#items--the-dual-layer-surface).
- The auto-emitted integration session keeps `agentic_build` and carries no model.
- The card shows a task-class chip, then the override's model chip or
  "model: chosen at dispatch". The manifest carries `model: ""` when none is authored,
  plus `why_model` when an override has one.
- **Manifest version.** A fresh build keeps the declared version from v8 onward.
  Earlier specs and specs without a version get v7. The builder rejects versions above
  `SUPPORTED_MAX_SCHEMA` in `route_at_dispatch_build.py` and reports both numbers.
  `--preserve-state` keeps the previous version and rejects a rebuild across the v8 boundary in either direction.

```json
{"id": "s02", "title": "Cut over", "task_class": "linchpin",
 "model": "Opus", "reasoning": "xhigh",
 "why_model": "One-shot migration; the default opus@high has failed this shape before.",
 "items": ["w-02"], "prompt": "..."}
```

#### Model + reasoning rubric — steer by session KIND

> **Schema v8:** pick the session's `task_class`; the class default resolves at
> dispatch. `model`/`reasoning` are an optional override — use this table only to
> justify one (with `why_model`), never to fill every session.

<!-- routing-ssot: vN (stamp with your own SSOT's revision) -->
> **Canonical source:** `~/.claude/model-routing.yaml` (`task_classes:`) is the
> AUTHORITY for the defaults below — this table is the prose rationale behind
> those rows, not the source of truth itself. If this table and the SSOT ever
> disagree, the SSOT wins; update this table to match (`verify-routing.sh --full`
> check (c) enforces the version stamp above stays in lockstep with the SSOT).
>
> **2026-12-23 (routing v50): the `Opus` token now serves Claude Opus 5.6 and `Sonnet` serves Sonnet 5.6**, at
> the prices of 5.5. No pin moved, and no 5.6 measurement decides a row here: numbers keep the model they were
> measured on. Source: `evals/routing/results/2026-12-23/ROUTING-v50-FINAL-CHANGESET.md`.
>
> **2026-09-22 (routing v27): the `Opus` token served Claude Opus 5.5** — $4/$20 per MTok,
> default effort `medium`, thinking always on, cyber + bio safety classifiers. Every `Opus` measurement
> in this file was taken on **Opus 5** and is kept as history. No pin moved: Anthropic reports Opus 5.5
> at `medium` ≥ Opus 5 at `high`, DeepSWE has no Opus 5.5 row yet, and our own sweep has not run on it.
> Source: `evals/routing/results/2026-09-22/ROUTING-v27-FINAL-CHANGESET.md`.

Don't default every session to Sonnet / medium. Match the tier to the work. The skill *steers* with this rubric during the interview; it never silently auto-fills.

| Session kind | `model` | `reasoning` | `effort` | Why |
|---|---|---|---|---|
| Mechanical (rename sweep, formatting, codemod, doc edits) | `Haiku` | `low` | S | Well-specified, no judgement — fast + cheap wins. Haiku 5.5 takes the dial; `low` is the measured pick. Not for build work: on real tasks it passes as many as Sonnet but takes ~3x the time. |
| Standard build (CRUD, wiring, templated features, test scaffolds) | `Sonnet` | `low` | M | **Sonnet is the broad workhorse** (Sonnet 5.6 since 2026-12-21; 5.5 from 2026-09-28; Sonnet 5 from 2026-06-30) — near-Opus on coding/agentic at half the Opus price. `low` since SSOT v38: the Sonnet-climb canary measured Sonnet 5.5 · `low` at first-attempt 0.90 and 1.10 attempts per success over 10 real plan sessions, against 0.78 and 1.38 at `medium` (N=156); a failure climbs to `medium`, then `high`. |
| Integration / multi-file refactor / non-obvious debugging | `Sonnet` | `medium` | M–L | `Sonnet`·`medium` since SSOT v45: at `low` the first-try pass fell from 0.68 to 0.61 on review findings (N=207). History, v40 at `low`: the Sonnet-climb agentic canary finished 10 of 10 real plan sessions at 1.40 attempts each, against `Opus`·`high` at 90.5% finished and 1.91 attempts (N=347), and cost about half per finished session ($6.43 vs $11.29, re-priced from transcripts, n=9 vs 14). A failure climbs `medium`→`high`→`Opus`·`high`; `agentic_build` keeps `max_rework: 4`. The older calibration run (`Opus 5`·`high` dominating `Sonnet 5`·`high`, single attempt, no climb) is superseded for this class. A session you KNOW is hard from the start belongs in the linchpin row, or pin `Opus`·`high` with the reason. |
| Architecture, ambiguous tradeoffs, security-sensitive design, hard root-cause | `Opus` | `medium` | L–XL | On our own calibration run, **`Opus 5`·`medium` dominates the old `Fable`·`low` pin on both axes** — Opus 5 (GA 2026-07-24, same $5/$25 as 4.8) inverts the earlier dominance direction. Escalate `medium`→`high` on the two named triggers. **Do not pair Opus with `xhigh`/`max`** — `high`→`xhigh` is a DEAD RUNG (no measurable gain for materially higher cost) and `max` weak (marginal at best); `max` is operator-elected only. |
| Hard/frontier work — the plan's linchpin session (cross-cutting architecture spanning domains, one-shot irreversible adjudication, synthesis the rest of the plan rests on) | `Opus` | `high` | L–XL | On our own calibration run, `Opus 5`·`high` is the sweet-spot rung (`Fable`·`xhigh` is dominated). **Fable is escalation-apex only now** — since SSOT v39 the automatic rework climb stops at `Opus`·`xhigh` and never enters Fable, so reach Fable by AUTHORING the session on it (operator-elected) when the two named triggers persist (unsolved in prior rounds; whole-codebase/large-context synthesis where 1M context matters); it still draws usage credits (the `fable` alias resolves to `claude-fable-5-2` since 2026-11-09; the old "intermittently paywalled" note is stale — re-check `prices.fable`, never assume it), and a failed Fable dispatch **auto-degrades to Opus @ `high`** (plan-execute, per-target degrade). |
| Spike / research (throwaway prototype to learn) | `Sonnet` | `medium` / `high` | S–M | Value is in the thinking, not the polish. |

**Plan / execute by session KIND — Anthropic's own `opusplan` pattern.** Claude Code ships an `opusplan` alias that *"uses `opus` during plan mode, then switches to `sonnet` for execution."* Apply the same split here: **design / architecture / adjudication / synthesis sessions → Opus · `medium` (deep-reasoning default; `high` for linchpin/one-shot-irreversible); standard build / wiring sessions → Sonnet 5.6 · `low`; hard multi-file/agentic build → Opus 5.6 · `high`.** Route by what the session *does*, not by how hard the overall plan feels. **Fable 5 is the escalation apex, not a standing pick** — Opus 5 dominates it at every rung on our own calibration run; reach Fable only when the two named triggers persist past Opus·`high`.

**Two dials, two directions — tune `effort` before switching `model`, but know when a switch wins both.** `reasoning`/effort applies to *all* the tokens a session emits — text, tool calls, and thinking — and every one is billed at the **output** rate, so effort is a real cost multiplier, not a free quality knob. **Raise `reasoning` before upgrading `model` — but only up to each model's live ceiling**: Sonnet stops at `high` (`high`→`xhigh` was a dead rung for Sonnet 5 on our own calibration run — a small accuracy gain for materially higher cost; unmeasured on Sonnet 5.5 and 5.6, stop kept as policy) and **Opus 5 stops at `high` too** (`high`→`xhigh` is a dead rung — no measurable gain for materially higher cost — and `max` weak, marginal at best). **But the economics run both ways.** Because effort multiplies output-rate tokens, on a genuinely hard task a **stronger model at *lower* effort** can be both better and cheaper than a weaker model cranked hot — the canonical example from our own calibration run: `Opus 5`·`medium` beats `Sonnet`·`high` AND the old `Fable`·`low` pin on both axes. **Never pair Opus with `max` as a routine rung** (operator-elected only, for exceptional one-shots), and treat **Fable as the escalation apex, not a standing pick** — Opus 5 dominates every Fable rung on our own calibration run; Fable stays credit-metered/paywalled, and a failed Fable dispatch auto-degrades to **Opus @ `high`** (plan-execute). Keep `effort` about wall-clock and `reasoning` about depth: a session can be `effort: XL` / `reasoning: low` (lots of mechanical edits) or `effort: S` / `reasoning: high` (one hard decision). *(Pricing 2026-09-05, /claude-api-verified: Sonnet $2/$10 per MTok (Sonnet 5.6, the `Sonnet` token since 2026-12-21, and 5.5 before it kept Sonnet 5's price) — that is the STANDARD price since 2026-09-01, the scheduled rise to $3/$15 was cancelled, not deferred; Opus 5.5 $4/$20 — the `Opus` token since 2026-09-22 (Opus 5, GA 2026-07-24 at $5/$25, is still available); Fable 5.1 $10/$50 + usage credits, a normal reachable model — the old "paywalled" note was stale and had been quoted back at the operator as fact, so never assume it. On typical sessions the model gaps compress, which is why the Haiku/Sonnet rows optimise for cost.)*

#### Codex rubric — the `gpt-5.6-*` lane (dual-harness; 5.6-ONLY since 2026-08-13)

A session can be pinned to a **Codex model** instead of a Claude one. `build_plan.py`
validates and renders `gpt-6.2-sol` / `gpt-5.6-terra` / `gpt-5.6-luna`
exactly like the four Claude tokens above (no warning, a dedicated chip color) — the
only difference is the chip is slate "Codex" rather than teal/blue/amber/violet, and
`/plan-execute --harness codex` dispatches the session through the Codex CLI instead of
the Cowork picker. Evidence: DeepSWE 2026-07-27
(`evals/routing/external-priors-gpt56-2026-07.md`) — the same numbers back
`model-routing.yaml`'s `providers.openai`.

| Session kind | `model` | `reasoning` | Why |
|---|---|---|---|
| Mechanical (rename sweep, formatting, codemod, doc edits) | `gpt-5.6-luna` | `max` | $0.61, 67% DeepSWE — luna's ONLY usable rung; see the collapse warning below. |
| Standard build (CRUD, wiring, templated features) | `gpt-5.6-luna` | `max` | $0.61, 67% DeepSWE — moved off terra at v1.14 (operator-elected on price: 3 points for 6.5×). `gpt-5.6-terra`/`max` ($3.96, 70%) is the escalation, not the default. |
| Integration / multi-file refactor / non-obvious debugging (agentic build) | `gpt-6.2-sol` | `xhigh` | No DeepSWE row yet (gpt-5.6-sol read 71% at $4.70 on this rung) — sol's proven escalation rung. |
| Architecture, ambiguous tradeoffs, hard root-cause (deep reasoning) | `gpt-6.2-sol` | `xhigh` | Same cell as agentic build — the lane has no cheaper dedicated deep-reasoning rung. |
| Linchpin (one-shot irreversible, plan-foundational) | `gpt-6.2-sol` | `max` | No DeepSWE row yet (gpt-5.6-sol read 73% at $8.39 on this rung) — sol's ceiling; reserve for the rung that earns it. |

**⚠ Luna collapses below `max`.** `gpt-5.6-luna`'s DeepSWE accuracy falls off a cliff
as effort drops — `max` 67% → `high` 44% → `medium` 11%. Never pair `gpt-5.6-luna`
with any `reasoning` other than `max`; a "cheap" luna session run at a lower tier
isn't cheaper, it's broken.

#### GLM (zai) resolution — the `~/.claude-glm` tree (v1.21, 2026-08-30; opus-slot wire model → glm-5.4 at v46)

**You do not author GLM plans differently.** A plan's `model`/`reasoning` vocabulary
stays exactly as above — `Opus`/`Sonnet` + `low`…`max` — and the SAME plan directory
runs on either tree. When `/plan-execute` runs under the GLM tree
(`PLAN_EXECUTE_ROUTING_PROVIDER=zai`, or `CLAUDE_CONFIG_DIR=~/.claude-glm`), the
`providers.zai` profile in `model-routing.yaml` translates each manifest cell at
resolution time; nothing is re-authored:

| Manifest cell | zai resolution | What actually runs |
|---|---|---|
| `Sonnet` + `low` | `sonnet@low` | glm-5.3-flash @ low — the one sub-max rung, mechanical only |
| `Sonnet` + anything else (incl. unset) | `sonnet@max` | **glm-5.3-flash @ max** — the normal-work default |
| `Opus` + anything except `low` | `opus@max` | **glm-5.4 @ max** (5.3 through v45) — hard work, and the zai ladder's TOP rung |
| `Haiku` + any | `sonnet@`<its tier> | glm-5.3-flash (4.5-air is the rough zone; never a dispatch target) |
| `Fable` + any | `opus@max` | glm-5.4 @ max (no zai apex above it; a bare fable alias would otherwise land on FLASH — probed) |

**Escalation caps at `Opus`/`max`.** The zai ladder is `sonnet@max → opus@max →
STOP` — no fable rungs exist on that lane, and degrade keeps `max`
(`opus→sonnet@max`; effort-steep, unlike the Anthropic lane's high-landing).
Evidence: DeepSWE v1.1 `glm-5.3[max]` 69%±3/$3.99 · `glm-5.3-flash[max]` 63%±4/$0.24 ·
`glm-5.2[max]` 44%±2 (all glm-5.3-era measurements — **glm-5.4 has no benchmark row
yet**); z.ai's model docs recommend `reasoning_effort: max` for coding
(and for flash explicitly); live probes 2026-08-30 confirmed the Claude effort dial
reaches z.ai end-to-end (thinking chars on one prompt: `low` 49 / `max` 642 /
`xhigh` 1450) and that `-max` model-id suffixes are rejected client-side — effort
rides the dial, never the model id. v46: the opus slot serves
**glm-5.4** — served on the Coding Plan, probed live; **no glm-5.4-flash exists**
(sonnet stays glm-5.3-flash); the dial is live on 5.4 too (`low` 0-122 thinking
chars vs 276-524 at high/max on two hard prompts, n=1 — not cleanly monotonic;
z.ai's blog says looped models shift reasoning into implicit loop depth). Vendor
caveat: 5.4 "tends to get caught in overly long marathon thinking loops" — keep
output budgets bounded on max-rung sessions.

**Agent layer:**
- **`items`** (array of item IDs, required) — Items completed in this session.
- **`prompt`** (string, required) — The task body. `build_plan.py` writes it to `sessions/<id>.prompt.md`, wrapped with the item scope, a pointer to `sessions/<id>.context.md`, and the closeout contract. **Write only the task body — don't include closeout instructions yourself.** The subagent reads the generated prompt file; it is never JSON-escaped into the HTML.

  **Two traps that both look like success** *(added, each cost a lost edit)*:

  1. **`notes` on a session is the dashboard's RUNTIME notes area, not an authoring field.**
     `--preserve-state` rewrites it, so an authoring statement written into `notes` is silently
     discarded on the next rebuild and the edit reports success. Anything an author needs to
     survive belongs in `prompt`, `deliverable` or `why_model`.
  2. **`PLAN.html` never inlines prompt bodies** — it links `sessions/<id>.prompt.md`. So
     grepping the dashboard for prompt text ALWAYS returns 0, which reads as "my edit did not
     land" when the edit is fine. Verify prompt content against `sessions/*.prompt.md`; verify
     item and session *card* fields against `PLAN.html`.

  **Wargame contract (blind executability).** A dispatched session runs on a cheaper model with no one to ask — the prompt must leave it no judgment calls. For every non-trivial session prompt:
  - each move states its **expected observation** — exactly what the executor should see if the move worked;
  - each move names its **most likely failure**, what that failure signals, and the **counter-move**;
  - every fork carries a **trigger** — "if you observe X, take route B" — never "use judgment";
  - any assumption planning could not settle is marked **RECON NEEDED** with the exact check that settles it;
  - the prompt ends with **abort conditions**: the states where the executor stops and flags via closeout instead of improvising. Write one only for a state the OWNER must decide: a secret or a security risk, data loss, an action that cannot be undone or that leaves the checkout, a cut in scope, or a rule that must become weaker. Start it with `HARD STOP:`. For every other state (a test regresses, a count is over its limit, one more caller turns up) write a fork with its counter-move instead. Why: a plan stopped for its owner because 14 comments used a hyphen in place of a dash, and most of its later sessions held a stop of that size.

  The grade: could a mid-tier model run this session end to end without asking a single question? If not, the plan is banking the wrong things. (End-state verification still belongs in `verify.gates`/`deliverable`; this contract makes each *step* self-checking on the way there.)
- **`agent_instructions`** (array OR string, optional) — Extra agent-only notes. Rendered in the agent-spec and included in the generated context bundle.
- **`updated`** (string, optional) — ISO date.

**Dispatch block (`dispatch`, optional — drives `/plan-execute`):**
- **`subagent_type`** (string \| null) — The agent type `/plan-execute` dispatches. `null` (or omitted) = a **fresh `general-purpose` agent**: clean isolated context, and the per-session `model` IS honored. `/plan-execute` resolves it at dispatch to the `tier-<model>-<effort>` agent that binds the session's effort, or — for a cell with no tier agent — to `session-effort-worker`, which inherits the orchestrator's effort. This is the right default for almost every session. A named type (`"Plan"`, `"Explore"`, `"code-reviewer"`, `"epic-implementer"`, …) is also a fresh agent with that type's tools/prompt. The literal `"fork"` is a true fork that inherits the orchestrator's context **and runs the orchestrator's model (the per-session `model` is ignored — build warns)**; reserve it for the rare session that needs the live conversation context. *(Earlier docs called `null` "a fork" — incorrect; omitting `subagent_type` yields a fresh agent, not a fork.)*
- **`parallel_group`** (string \| null) — Sessions sharing a group whose deps are all satisfied dispatch concurrently in one batch. Members of a group MUST share the same `depends_on` set (validated). A member is bound by the frozen parallel-group contract — see "Parallel groups" below before using it.
- **`isolation`** (`"worktree"` \| null; 2026-08-12, contract M3) — declares that this group's members run in **separate orchestrator-managed git worktrees** (`git worktree add`). Group-level: every member must carry the same value, and a half-isolated group is refused. `"worktree"` is the ONLY legal value — a typo is refused, never quietly read as "no isolation" — and it never means the Agent tool's own `isolation: "worktree"` parameter, which is barred by name (measured to destroy untracked agent output). Absent/`null` = a shared-tree group, which stays legal.
- **`review_scope`** (array of repo-relative path prefixes, optional; 2026-08-20) — the directories this session's work lives in, e.g. `["skills/repo-health"]`. `/plan-execute` hands it to the `llm-review-*` gates as `PLAN_EXECUTE_REVIEW_SCOPE`, and the reviewed surface — the untracked list **and** the diff file the reviewer reads — is restricted to it. Declare it whenever another plan may be live in the same checkout: measured, three rework attempts were charged to sessions for findings in files they never touched, because the surface was the whole tree. Whole-component prefix (`skills/x` does not match `skills/xy`). An empty scoped surface is refused (`INDETERMINATE`), never passed, and every dropped path is printed — so a scope that is *wrong* (the session edited outside it) is visible, not silent. Absent → the whole tree, the pre-2026-08-20 behaviour. **Keep it honest:** a scope narrower than the session's real footprint hides work from review; when in doubt, widen it or leave it out.

#### Log events a session writes or reads (`log_events`, optional; 2026-12-10)

```json
"log_events": {"writes": ["auto_halt"], "reads": ["run_start"], "roundtrip_test": "scripts/test_run_log.py"}
```

Every key is optional. `writes` and `reads` are lists of event names; `roundtrip_test` is a test file path. A wrong type or any other key is a build error. `build_plan.py` prints a warning, and never refuses, when:

- a session reads an event another session writes and has no `roundtrip_test` (missing, empty or blank);
- a session reads an event that no session declares it writes (usually a typo in a name).

Add a `roundtrip_test` that writes through the real writer and reads back through the real reader. The check finds a missing declaration only. It does not prove that the named test exists or runs both sides. A plan with no `log_events` is not checked.

#### Build-time advisories on a plan's own text *(2026-08-21)*

Three warnings, printed by `build_plan.py` at build time and folded into every
`plan_mutate` mutation's `validation_warnings` — one definition, both call sites, in
`skills/plan-builder/scripts/plan_limits.py`. All three are ADVISORY: none refuses a build.

| Advisory | Fires when | Why it exists |
|---|---|---|
| wide session | a session declares writes across more than `SESSION_TOUCHES_P90` (6) files | one LLM review pass samples a surface that size at 15–31% recall, so rework keeps finding new things in untouched code and the session may not converge |
| stale prose reference | a session's or item's PROSE names a session id (`sNN`) or an item id (`<prefix>-NN`, where the prefix is one the plan's own items use) that the plan does not have | measured over all 29 plans here, counted by HIT: **9 real** — one plan naming a session that was split into `sNNa`/`sNNb`, another naming it three times, and a third referencing a dropped `cal-01` five times while carrying only `cal-02`/`cal-03`. No schema check can see any of them, because prose is not a reference the schema resolves, and the next builder follows it. Four shapes are deliberately skipped — a path segment, a hyphenated compound, a quoted notice, and a sentence that negates the id (*"no s04b exists"*) — without which the sweep runs at 33% precision |
| embedded program | a session prompt carries a heredoc of `EMBEDDED_PROGRAM_LINES` (10) or more lines | review reads prose and cannot run code; see SKILL.md's "Never leave a PROGRAM embedded in a build session's prompt" |

**Splitting a session is the moment the second one fires.** Split `sNN` into `sNN`/`sNNb`
and every sibling prompt that named the old scope is now describing work that moved. Re-read
the warning rather than dismissing it — that is exactly the defect it was measured on.

- **`integrates_group`** (string, optional; contract §3) — this session is the named group's **integration session**: it depends on every member, declares the union of their gates (plan-execute re-runs them on the merged tree after the session closes; the session itself runs the members' focused tests, never a whole-suite gate), and owns the group's single git action. Declared, never derived. For a **worktree-isolated** group you do not write it — `build_plan.py` emits it (see "Parallel groups" below) — but an author-written one is left untouched.
- **`depends_on`** (array of session ids) — These sessions must be DONE/terminal before this one is dispatched. No cycles, no dangling refs (validated).
- **`depends_why`** (object, optional; spec only, not in the manifest) — for a session id in `depends_on`, the result this session needs from it, e.g. `{"s01": "scripts/table.py: the table that s01 writes"}`. The text must name a path in the `touches` of that session, or one of its item ids; an id that is not in `depends_on` is refused. Checked on the first build only (see "Parallel groups").
- **`requires_human_checkpoint`** (bool) — If true, the loop sets this session to `AWAITS_REVIEW` and halts before dispatching it; the human continues with `/plan-execute … --resume`. **Requires the `checkpoint` decision brief below — build error without it.**
- **`checkpoint`** (object — **required when `requires_human_checkpoint` is true**, forbidden keys otherwise validated) — the decision brief `/plan-execute` presents when the gate parks the plan. Fields: **`reason`** (string, required) — why a human must look: what is irreversible or judgment-laden here, written in plain language for a reader with no context; **`decision`** (string, required) — the specific question the human answers; **`options`** (array of strings, optional) — the 2-4 concrete answers. If no real decision exists (the answer would always be "proceed"), don't declare the gate: use a `verify` gate or `checkpoint_policy: "notify-and-continue"`. Carried verbatim into `manifest.json`; `/plan-execute`'s `checkpoint` action and `PYBP checkpoint` output surface it as `checkpoint_brief`. `/plan-execute` records the owner's answer with `plan --resume --answer-file`, so a session prompt needs no step that writes the answer to a file.
- **`max_retries`** (int 0–5) — Reserved for transient-error retry (v1.5). Semantic failures never retry.
- **`depends_on_policy`** (`"all"｜"completed_or_terminal"`, optional, default `"all"`) — how the session treats an upstream dep that **terminally failed**. `"all"` (today's behaviour) is a hard AND: every dep must complete or the session never dispatches. `"completed_or_terminal"` lets the session dispatch over the **completed subset** even when a dep terminally failed — for a capstone/synthesis session that should degrade rather than be stranded by one upstream stumble. Carried into `manifest.json` for `/plan-execute` to honour; a session using it should say in its prompt how it degrades (which items become `no-data`). *(Encodes the hardening that a prompt clause alone cannot: without this key the DAG silently strands the capstone.)*
- **`codex_shell`** (object, optional; 2026-07-29) — **the shell capabilities this session needs when a `codex exec` process runs it** (under `/plan-execute --harness codex`, or a Codex-pinned session on the Claude harness). Omit for work confined to the repo. The default dispatch is `--sandbox workspace-write`, MEASURED on codex-cli 0.145.0 to deny **writes outside the repo workspace**, **all network** (`CODEX_SANDBOX_NETWORK_DISABLED=1`), and **nested `codex exec` / vendor CLIs** (`failed to initialize in-process app-server client`). A session needing any of those must declare it, or a Codex run dispatches it and fails it after paying for it. Fields:
  - **`writable_roots`** (array of paths) — extra roots the session may write, e.g. `["~/.gearbox-state/<own-subfolder>"]` when the plan's artifacts live outside the repo (never `~/.gearbox-state` itself or a folder that contains the uv root: that session is unroutable). `~` is expanded at build time (inside a quoted TOML string the shell cannot). Renders `-c sandbox_workspace_write.writable_roots=[…]`.
  - **`network`** (bool) — live network for the dispatched session. Renders `-c sandbox_workspace_write.network_access=true`.
  - **`env_include`** (array of environment-variable names) — explicitly forward only these parent variables to commands spawned by Codex. Credential values never enter the plan, command, receipt, or log. The runner adds `PATH`, `HOME`, and `TMPDIR`, then renders `shell_environment_policy.inherit=all`, `ignore_default_excludes=true`, and the exact `include_only` allowlist. Wildcards are rejected.
  - **`sandbox`** (`"workspace-write"` default | `"danger-full-access"`) — `danger-full-access` is the ONLY thing that grants **nested agent dispatch** (a session shelling out to `codex exec` / `claude -p` / another vendor CLI), and it hands that session an **unsandboxed** shell. Two build-time rules: it **forbids** `writable_roots`/`network` beside it (already granted; the command must have one reading), and it is legal ONLY on a session a human already gates — `dispatch.guards_irreversible`, `requires_human_checkpoint`, `task_class: linchpin`, or `peer_triggers: [irreversible_change]`. `build_plan.py` refuses an ungated one and `run.py` refuses again at dispatch (`UngatedFullAccessSession` → `BLOCKED` + halt): the gate protecting an unsandboxed agent must not be enforced only by the tool that wrote the manifest.

  Absent/empty ⇒ the emitted command is byte-identical to the pre-2026-07-29 form, so existing plans are unaffected. The grant is disclosed in the `begin` translation receipt (`shell` line), each member's `codex_shell_grant`, and the `codex_dispatch` ndjson event. Full contract, probe by probe: `../plan-execute/references/dual-harness-contract.md` § 4.5.
- **`model_fallbacks`** (array of model-name strings, optional) — machine-readable degrade ladder the runner applies **before dispatch** if the primary `model` is unavailable (e.g. `["Opus"]` for a `Fable` session that must degrade to **Opus** (Opus 5.6 since 2026-12-21) if the Fable dispatch is refused — access/entitlement/quota, *not* a paywall: the 2026-07 suspension note is retired, see `model-effort-guidance.md` and the SSOT `prices.fable`). Beats prompt-text "degrade to X" prose, which is never read if allocation fails before the prompt runs.
- **`reasoning_fallbacks`** (array of reasoning-tier strings, optional) — the reasoning tier to pair with each `model_fallbacks` entry — pair it with the SSOT `degrade.effort_on_degrade` landing, which is `high` for BOTH Opus and Sonnet (e.g. `["high"]`). Never `xhigh`: it is a dead rung on Sonnet and escalation-only on Opus since v1.20, so no degrade may land there.

If `dispatch` is omitted, defaults apply: `subagent_type=null`, `parallel_group=null`, `depends_on=[]`, `depends_on_policy="all"`, `requires_human_checkpoint=false`, `max_retries=0`, `model_fallbacks=[]`, `reasoning_fallbacks=[]`.

**Verify block (`verify`, optional — the "don't ship trash" gate):**

Declares automated gates that MUST pass before a session's self-reported `DONE`
actually becomes `DONE`. `/plan-execute` runs them at the apply boundary, BEFORE
shipping; absent → today's behaviour (DONE is taken at face value).

```json
"verify": {
  "gates": ["llm-review-medium", "code-review-gate"],
  "on_fail": "rework",
  "max_rework": 2,
  "require_evidence": true
}
```

- **`gates`** (non-empty array; may be **omitted** when `require_evidence` is set) —
  ordered gate ids resolved through the SAME registry as
  `post_session.pre_deploy_gates`: `.claude/eval-gates.json` merged over the
  skill-bundled defaults (`eval-smoke-baseline`, `code-review-gate`, `llm-review-low`, `llm-review-medium`, `llm-review-high`). Any custom gate id (such as a project test gate) must be defined in `.claude/eval-gates.json` on `main` first — an unknown gate id is a **build-time error**. Gates run sequentially; all must pass.
- **`on_fail`** — `rework` (default) or `halt`. `rework` re-dispatches the session
  with the gate's (redacted) output appended as feedback; `halt` stops for a human.
- **`max_rework`** (int 0–5, default 2; 4 for an `agentic_build` session with no pinned model, since SSOT v40) — the bound on the rework loop. After it's
  exhausted, the session goes `BLOCKED` + halt.

  **Default to 2–3. Size to the apex only when the session genuinely needs it (revised
  2026-08-27).** Every rework round is a full re-dispatch plus a full re-run of every gate,
  and the rounds are not free: measured on the cross-family-review-gate plan
  (2026-08-25/26), apex-sized budgets of 5–6 bought 11 rework rounds across 11 sessions,
  each round paying the ~9-min deterministic suite before the paid review even started.
  Reserve apex sizing for the sessions where an unattended climb to the apex model matters
  more than wall time — `linchpin` work, or a hard root-cause session expected to defeat
  its authored tier. Everything else takes 2–3 and parks `BLOCKED` for the operator when
  that runs out, which is the cheaper failure.

  **Sizing `max_rework` against the escalation ladder — DERIVED, not asserted (ESC-04,
  s07).** On a plan stamped `plan_schema_version` ≥ 6 with `escalation` not opted out (the
  default), `max_rework` doesn't just bound retries — it bounds how far the session's
  UPWARD escalation (ESC-02/ESC-03, see the `escalation` field above) can climb before the
  loop exhausts. One number everywhere: **rework 1 = the same-tier retry** (the stuck
  protocol needs two same-signature failures before it arms), **rework 2 = the first
  escalated attempt** (one rung up), and each further rework climbs one more rung. So
  `max_rework = 1 + (escalate() calls from the session's authored cell to the ladder's
  apex)` is the number that lets a persistently-failing session actually REACH the apex
  rather than exhausting mid-climb and parking `BLOCKED` for the operator one or two rungs
  short. `references/plan-harden/model-lint.md`'s `max-rework-cannot-reach-apex`
  rule computes this live via `resolve_route`, never a hardcoded ladder — but size it right
  at authoring time using these worked examples (Claude lane, verified against the live
  SSOT 2026-08-15, re-measured against SSOT v39 — the automatic fable rungs
  were WITHDRAWN by the apex revisit (1/4 fable climbs converted since v28), so the
  Claude-lane apex is now `opus@xhigh`;
  `sonnet@high → opus@high → opus@xhigh`, then it stops):

  | Session's authored cell | Ladder to apex | `max_rework` to reach `opus@xhigh` |
  |---|---|---|
  | `opus@high` (the `linchpin` default) | `opus@high → opus@xhigh` | **2** |
  | `opus@medium` (the `deep_reasoning` default) — needs `opus@high` first, one extra rung | `opus@medium → opus@high → opus@xhigh` | **3** |
  | `sonnet@high` (the `standard_build` ceiling) | `sonnet@high → opus@high → opus@xhigh` | **3** |
  | `sonnet@medium` (the `agentic_build` default since SSOT v45, which defaults to `max_rework: 4` — it reaches `opus@high`; also the first climb from the `standard_build` default) — needs `sonnet@high` first | `sonnet@medium → sonnet@high → opus@high → opus@xhigh` | **4** |
  | `sonnet@low` (the `standard_build` **default** since SSOT v38; the `agentic_build` default v40..v44) — needs `sonnet@medium` and `sonnet@high` first | `sonnet@low → sonnet@medium → sonnet@high → opus@high → opus@xhigh` | **5** |

  A session AUTHORED on fable (operator-elected) still climbs inside fable,
  `fable@medium → fable@high → fable@xhigh`; nothing climbs INTO fable since v39.

  **The ceiling is 5 because the longest ladder is 5** *(5 → 6, 6 → 7 on
  2026-08-25, 7 → 8 when SSOT v38 made `sonnet@low` the `standard_build`
  default, 8 → 5 when SSOT v39 withdrew the three automatic fable rungs;
  a spec authored at 6–8 is refused on its next build — lower it to 5 or less)*. The cell most plans author most of their build sessions at needs every one of
  those rework rounds to reach the apex, and the old cap of 5 made that session UNAUTHORABLE: the
  right number was refused by the builder, and the model-lint could only recommend clamping to
  a number that still cannot get there, which reads as compliance and is not. The ceiling now
  comes from the ladder itself: `plan_limits.MAX_REWORK_CEILING`, pinned by a test that walks
  every starting rung through `resolve_route.escalate` and fails if the SSOT's longest ladder
  ever grows past it. Authoring a session below its own row above is still legitimate — it
  accepts early exhaustion — but it is now a CHOICE rather than the only buildable option.

  A session sized below its own row above exhausts before reaching the apex and parks
  `BLOCKED` for the operator. Since the 2026-08-27 revision that is the DEFAULT posture, not
  an accident: a persistent failure below the apex usually needs a human more than it needs
  a bigger model, and the operator can always redispatch at a higher tier by hand. Set
  `escalation: false` instead when the session should stay pinned to its authored cell no
  matter how many times it fails (a calibration run, a canary).
- **`require_evidence`** (bool, default `false` — **Vista ③**) — when `true`, the
  session's closeout MUST carry an `evidence` array (paths to proof-of-engagement
  artifacts: eval JSON, a `grep -c <log-event>` count > 0, a screenshot, a
  transcript). `/plan-execute` refuses `DONE` at `verify-finalize` until every
  listed path exists and is non-empty — a miss reworks/halts like a failed gate. May
  stand alone (no `gates`). Steer it onto sessions where a metric could move without
  the mechanism truly engaging. A bug-fix session always sets it, with the failing
  reproduction from before the edit and the passing run after it as the two paths.
- **`checks`** (array of objects, optional) — **named evidence-artifact contracts** that
  turn a load-bearing hardening from prompt prose into a machine-readable requirement.
  Each item is `{"name": <str>, "evidence_path": <str>, "assert": <str, optional>}`:
  `evidence_path` is the artifact the session MUST produce (the runner asserts it exists +
  is non-empty at `verify-finalize`, via the same enforcement as `require_evidence`);
  `assert` is a human-readable description of what the artifact must show. `checks` renders
  as an **Evidence contracts** list in the session prompt and seeds the closeout `evidence`
  example with these paths. Composes with `require_evidence` (pair them so the existence
  gate fires); may also stand alone as a valid verify block. Use it when a hardening clause
  ("build over the completed subset", "log a commit-boundary event", "diff the structural
  status") would otherwise be un-checkable prose — name the artifact that proves it ran.
  Example:
  ```json
  "checks": [
    {"name": "coverage-map", "evidence_path": "_evidence/s09/coverage-map.json",
     "assert": "each upstream dep marked shipped|no-data"}
  ]
  ```

- **`blocking_rule`** (non-empty string, optional) — what blocks this session's automated
  review, written when the plan is built and carried into `manifest.json` unchanged. With
  it, a finding blocks only when it breaks one listed condition. `build_plan.py` prints one
  warning naming each session that has an `llm-review-*`, `cross-family-review-*` or
  `adversarial-review` gate and no rule; the plan still builds. Write two or three numbered
  conditions, each a failure a test could show. A rule with a phase-level default is
  overridden by the session's own. Example:
  ```json
  "blocking_rule": "1. an unreviewed session can reach DONE\n2. a blocking finding is dropped from the ledger\n3. a plan built before this change no longer builds"
  ```
  - **Structural fields over prose heuristics:** `plan-builder` guards and
    `verify.blocking_rule` checks must rely on structural spec fields (such as `touches`,
    `verify.gates`, or `locked`) or a fixed documented phrase list rather than open-ended
    English prose regex heuristics, which invite non-converging review rounds on phrasing variants.
  - **Explicit non-goals for static analyzers and judges:** For static analyzers,
    AST ratchets, or sandbox/report judges, ALWAYS include an explicit `Non-goals:` clause
    naming out-of-scope adversarial inputs (e.g., local stdlib shadowing, dynamic aliasing,
    type-annotation side effects) before the first build so review gates converge instead of
    probing unbounded edge cases.
  - **One-line threat-model scope:** Include a 1-line threat-model scope
    (e.g. `Threat model: local single-user host` vs `Threat model: untrusted external input`)
    so reviewers grade against the real trust boundary instead of inventing kernel-level
    concurrent-fd or multi-tenant requirements on single-user helpers.

- **`locked`** (array of strings, optional; `plan_schema_version` 8+) — repo-relative
  paths of check files the session must not edit (tests, fixtures, gate scripts). No
  leading `/`, no `..`, no glob characters. The build refuses a path that exists but is
  not a regular file (a directory, FIFO, device), or is or sits under a symlink; a path
  that does not exist yet is left for `begin` to refuse. Per session only — a phase-level
  `locked` is refused. A session `verify` holding only `locked` is valid and keeps its
  phase's gates; with no gates, `require_evidence` or `checks` on either, it is refused. Carried into `manifest.json` with the rest of
  `verify`. Contract §5.

Phase-level default: put `verify` on a `phases[]` entry; a session with `"phase":
"pN"` inherits it, and its own `verify` overrides. **Author a verify gate on every
session whose `deliverable` is checkable** — tests for code, `/eval --smoke` for
search/scoring, `code-review-gate` for ship-ready work. A verify gate is how a plan
self-drives safely: it turns "did the agent really finish?" from a human read into
an automatic check. See `../plan-execute/references/verify-gates.md`.

#### LLM review level by task class (s10 RV-02 — steering, never silent auto-fill)

Three bundled argv gates run a **headless `/code-review`** over the session's
working-tree diff in a **fresh context**, and turn its findings block into an exit
code (`0` no findings · `1` findings · `2` INDETERMINATE — see
`../plan-execute/references/verify-gates.md` → "LLM review gates"). Propose one per
**ship-ready** session from its `task_class`:

| `task_class` | Gate id | Reviewer when the session's model is a Claude token | Why this depth |
|---|---|---|---|
| `mechanical`, `standard_build` | `llm-review-low` | `cross-family-review-low` | Few, high-confidence findings. A rename sweep or a templated CRUD wire-up doesn't need a reviewer speculating; it needs the one real mistake caught cheaply (~30 s). |
| `agentic_build` | `llm-review-medium` | `cross-family-review-medium` | Multi-file integration is where non-obvious breakage lives. Medium verifies candidate findings by running the code before reporting (measured), so the extra minute buys confirmed bugs, not guesses. |
| `deep_reasoning`, `linchpin` | `llm-review-high` | `cross-family-review-high` | Broader coverage, and explicitly allowed to raise **uncertain** findings. On architecture / security / one-shot-irreversible work an uncertain finding is worth a human minute; on a rename it is noise. |

**Decided 2026-08-25: REPLACE, at the same level, never stack.** For a
ship-ready session whose `model` is a Claude token (Sonnet/Opus/Haiku/Fable),
propose the `cross-family-review-<level>` gate from the table above **instead
of** `llm-review-<level>` at that same level — one reviewer per rework
attempt, and Codex (the other family) is the one reading Claude's own diff.
This applies at every level, not just `agentic_build`. For a session whose
`model` is a Codex token (`gpt-5.6-*`), keep `llm-review-<level>` unchanged —
there, Claude reading the diff already IS the other family, so no substitution
applies.
The Claude reviewer is Sonnet from 2026-10-11 (`llm_review_gate.py
--reviewer-model`, default `sonnet`; `opus` before that). In the 2026-10-10
reviewer test (20 broken + 20 correct eval diffs,
`~/.gearbox-state/eval/rev-calibration-20261010/`) Sonnet separated broken from correct
diffs at least as well as Opus, at under half the list price. The Codex reviewer
for Claude-built sessions is unchanged: the rule is two different model makers on
every review.

[HARDENED:codex-r0 V-1] **Never declare both gates on the same session.** A
single session must not carry both `llm-review-<level>` and
`cross-family-review-<level>` — `land` re-runs the union of every session's
gates, and the findings ledger is keyed on level (extended with the reviewer
for exactly this reason). REPLACE means replace, never stack.

Three plain exceptions to the REPLACE rule:

- **A plan whose own sessions build the cross-family gate cannot use it** —
  circular: the gate can't review the code that makes it exist (this plan is
  the example).
- **A restricted repo degrades to an on-box HUMAN checkpoint automatically.**
  The author does not choose this — it is not an automated same-family
  review either.
- **A box with no working Codex degrades the same way** — on-box HUMAN
  checkpoint, not a silent fallback to `llm-review-<level>`.

**The level is a spend decision too.** Measured on a ten-line diff: low ~$0.53,
medium $0.58–0.72, high $0.75–3.40 per run — and a gate re-runs on every rework
attempt. A ~6× spread is why the level follows `task_class` instead of defaulting
to high.

Rules that keep this honest:

- **Ship-ready sessions only.** A spike, a research session, a decision session or a
  docs-only session gets no review gate — there is no diff worth a reviewer's fresh
  context, and a review gate on a session that ships nothing is a tax with no catch.
- **Propose, don't auto-fill.** Name the level and the reason ("agentic_build →
  `llm-review-medium`"); the author confirms, drops it, or moves a level. Silent
  insertion is how plans acquire gates nobody understands and everybody overrides.
- **Stacks with `adversarial-review`, doesn't replace it.** A session with
  `peer_triggers` still needs its `adversarial-review` gate: that is a *second model*
  arguing about the design; this is a *fresh context* reading the diff. Different
  reviewer, different question — declare both.
- **Not `code-review-gate`.** Despite the name, that id is the project's
  DETERMINISTIC test/lint gate (see `.claude/eval-gates.json`). Never overload it.
  `cross-family-review-*` is likewise not `code-review-gate`.
- **Order matters.** Put the deterministic gates first (`gates: ["code-review-gate",
  "llm-review-medium"]`) — gates run sequentially and stop at the first failure, so a
  broken build should fail on the cheap test gate, not after paying for a review.

```json
"verify": {
  "gates": ["code-review-gate", "llm-review-medium"],
  "on_fail": "rework", "max_rework": 2
}
```

#### Closing acceptance review (`acceptance_review`, optional — the plan-level gate)

<!-- added. Verify gates check the PARTS; this checks the WHOLE. -->

- **`acceptance_review`** (bool, default `false`) — marks THE closing session that
  validates the **plan's** objectives, not one session's. At most one session per plan
  may set it (a second is a build error). Carried into `manifest.json`; read by
  `/plan-execute` (it surfaces this session's verdict at `complete` instead of a bare
  "success") and by plan-harden's `acceptance-review-missing` lint. `build_plan.py`
  warns at build time when a plan of ≥4 sessions declares none.

**Why it exists.** Verify gates, `require_evidence` and the structural DONE-gate all
answer *"did THIS session finish?"*. Nothing answered *"did the PLAN achieve what it
set out to?"* — and a plan whose every session closed `DONE` can still miss its
objectives: `deviations` accumulate session by session, items get parked
`DEFERRED`/`WONTFIX`, and each local gate passes while the integrated outcome goes
unexamined. That is the verification/validation split, and this session is the
validation half. (`epic-dev` has had the equivalent for a while: its Phase-8
requirements-traceability quality gate, run by a deliberately isolated agent.)

**Author it as a normal session** — it needs no new runtime machinery, only these
choices:

| Field | Value | Why |
|---|---|---|
| `dispatch.subagent_type` | `null` (fresh agent) | Isolation is the point. The orchestrator that drove the plan is the *last* reader who should judge it — it shares every optimistic assumption the closeouts made. Never `"fork"`. |
| `dispatch.depends_on` | every other terminal session | Makes it structurally last; the graph, not prose, enforces the ordering. |
| `task_class` | `deep_reasoning` | Cross-session synthesis over ambiguous evidence. Resolves to `Opus`/`medium` under `active_provider: anthropic` — keep `model`/`reasoning` in step with the resolver, or plan-harden's `task-class-model-mismatch` fires. Escalate the MODEL to `Fable` only for a very large plan whose closeout+repo corpus is a genuine large-context read. |
| `items` | `[]`, or one tracking item | Its deliverable is a judgement, not a work item. |
| `verify.require_evidence` | `true` | The verdict must exist as a file, not as chat narration. Pair with a `checks` entry naming the report path so the artifact contract is machine-checked. |
| `verify.gates` | omit diff-only `llm-review-*` / `cross-family-review-*` | Read-only acceptance sessions write only outer `_evidence/` (`recorded_base == HEAD`), so diff-only review gates always halt on `empty_surface`. |
| `dispatch.requires_human_checkpoint` | `false` | That gate fires *before* dispatch. The decision comes from the closeout instead — see below. |

**Build-time guard against diff-only LLM review gates.** `build_plan.build()`, `_print_shipping_dry_run()`, and `validate_spec.py` refuse any `acceptance_review: true` session that resolves an `llm-review-*` or `cross-family-review-*` gate (including `*-canary`) when the session is read-only (no repo-relative non-evidence `touches`, or its `prompt`/`agent_instructions` forbid repo code edits). `_has_code_touches()` is the primary structural signal; `_prompt_forbids_code_edits()` is deliberately a bounded canonical-phrase heuristic (not general English NLU) that catches explicit read-only / no-code-edit bans while ignoring scoped exceptions and edit redirects. Rely on `verify.checks`, `verify.locked`, and `land`'s whole-branch review (`llm-review-high`) instead — including `spec_ref` acceptance sessions that only append to `SPEC.md`. If a diff-only gate is inherited from a `phase`, move the acceptance session out of that phase, move the gate onto writer sessions, or set an allowed non-empty `verify.gates` override (e.g. `["code-review-gate"]`, since `verify.gates: []` is invalid). If the session also sets `dispatch.integrates_group`, split `integrates_group` onto its own integration session (`parallel-group-contract.md` §3) rather than combining it with a read-only `acceptance_review`. In `plan_mutate`, pre-existing `(session_id, gate)` violations downgrade to warnings via per-pair baseline tracking, while any newly introduced violation raises `MutationError`.

**Optional verdict gate.** Add `"acceptance-closeout"` to this session's `verify.gates` to refuse a `DONE` over a failing criterion.
When the session selects or inherits this gate, the builder checks the prompt with the executor's parser.
Use the heading `Acceptance criteria:` on its own line. Number the criteria from `1.` without gaps.
Report and criteria-list format: `../../plan-execute/references/land-and-finish.md` § "The `acceptance-closeout` gate (opt-in)".

**The verdict drives the checkpoint, conditionally.** Tell the session in its `prompt`:
set `human_checkpoint_reason` **unless every result is `ACHIEVED`** (a `GAP` or a `NEVER CHECKED` result parks the plan; the one exception is the after-landing measurement criterion, which may stay `NEVER CHECKED` until its due date and is then reported with that date), phrased as the
decision the human actually has to make (accept the gap or the unchecked result as-is · dispatch a
gap-closing or checking session · descope it explicitly) — the harness's own rule is that a gate
whose only sane answer is "proceed" should not exist. A clean verdict (every result `ACHIEVED`, none `GAP` or `NEVER CHECKED`)
therefore lets the plan complete without a halt; only an all-`ACHIEVED` review does, and `GAP` and `NEVER CHECKED` both park it, with the verdict recorded in the
session's notes and its report artifact. When it *does* park the plan, the operator
acks it via the post-session-checkpoint procedure in
`../plan-execute/SKILL.md` § "Operator gotcha" (`--resume` would re-dispatch it).

**Prompt shape.** The acceptance criteria live verbatim in this session's `prompt`
(numbered, one checkable statement each — 3–7 is the useful range) plus a one-line
summary in its `deliverable`; there is no separate plan-level criteria field. The task
body should tell it to:

1. Read the criteria below, then `_closeouts/*.json` for every session — `notes`,
   `deviations`, `items_blocked`, `learnings`, `degraded_from` — and PLAN.html for any
   `DEFERRED`/`WONTFIX` item. When the manifest carries `out_of_scope`, also check the
   scope boundary both ways: nothing ruled out got built anyway, and no accumulated
   deviation quietly descoped work the criteria depend on.
1a. **AI user check first.** The builder writes this step into the session's context file (`prototypes.CLOSING_CHECK`), so the prompt does not repeat it: a fresh agent uses the finished result with the owner's words only, and a fault that defeats those words is a `GAP`. It runs before step 1, because a reviewer who read the closeouts first cannot see the result as a user does.
2. **Verify each criterion against the repository/system itself**, not against the
   closeouts' claims. A closeout is a report; the criterion is about reality. Quote
   `file:line`, a command's output, or a test result per criterion.
3. Return a verdict per criterion (`ACHIEVED` / `GAP` / `NEVER CHECKED`, with the evidence) plus one
   overall verdict, and write it to the report path named in `verify.checks`.
3a. **Three results.** `ACHIEVED`: a check ran against the criterion or requirement and passed. `GAP`: a check ran and failed or shows it part met. `NEVER CHECKED`: no check ran against it; a check that exists and did not run counts as never checked. It is not a pass and not a gap; the evidence says why none ran. Keep every other rule of this review.
3b. **Write-back.** When the plan folder's `spec.json` has a `spec_ref`, append one line per requirement id of that plan line of SPEC.md into the `## Results` section of the file `spec_ref.path` names, in exactly this form (contract `skills/spec-builder/references/contract.md` section 8): `- <ID>: <ACHIEVED | GAP | NEVER CHECKED> — <YYYY-MM-DD> — <plan folder> — evidence: <path, command or the reason>`; regex `^- ([A-Z][A-Z0-9]*(?:-[A-Z][A-Z0-9]*)*-?\d+): (ACHIEVED|GAP|NEVER CHECKED) — (\d{4}-\d{2}-\d{2}) — (\S+) — evidence: .+$` (matching both `R1` and multi-hyphen epic IDs such as `E01-FR-1`). Lines are appended, never edited, so a re-run adds a second line for an id and the newest line counts; set the status of that plan's own line in `## Plans` to `done` (also with a `GAP`: the result line keeps it open for the next plan); change only `## Results`, that status and the `updated` date.
4. Ship it in the eval-deliverable shape `/plan-execute` § PS-02 requires — one
   rendered one-pager with the data inline, plus a decision card of **at most three**
   options. Never a narration wall, never a multi-page HTML maze.
5. **Do not recommend `claude ultrareview`** (operator decision: it bills
   $5–25 per run and nobody ran it). The whole-plan review now runs at land: the
   `llm-review-high` gate is flagged `at_land`, so `/plan-execute`'s land runs the
   code review over the plan's accumulated diff next to the adversarial review, and
   one repair round takes the findings of both (`verify-gates.md` § "At plan close").

```json
{
  "id": "s12", "title": "Acceptance review", "model": "Opus", "reasoning": "medium",
  "effort": "~45m", "task_class": "deep_reasoning", "acceptance_review": true,
  "items": [],
  "human_summary": "Independent check that the plan actually delivered what it promised — not that each session said it was done.",
  "deliverable": "A one-page acceptance report with a verdict and evidence for each criterion, plus a decision card for any gap.",
  "why_model": "Cross-session synthesis over ambiguous evidence (deep_reasoning -> Opus/medium); a fresh agent so it doesn't inherit the orchestrator's optimism.",
  "prompt": "Check the plan and write the verdicts to _evidence/acceptance-review.md. End with a CLOSEOUT line and one C<n> line per criterion.\n\nAcceptance criteria:\n1. The old plans still open.\n2. After-landing measurement. Check the first scheduled run.",
  "dispatch": {"subagent_type": null, "depends_on": ["s09", "s10", "s11"], "requires_human_checkpoint": false},
  "verify": {
    "gates": ["acceptance-closeout"],
    "require_evidence": true,
    "checks": [{"name": "acceptance-report", "evidence_path": "_evidence/acceptance-review.md",
                "assert": "one verdict line per criterion, each citing file:line, a command output, or a test result"}]
  }
}
```

**Shipping block (`post_session`, optional — drives version-control + deploy posture):**

Declares what `/plan-execute` does AFTER a session's closeout is applied — commit, push, open a PR, run pre-deploy gates, deploy. Plan-declared shipping is **pre-authorized** (example-project's CLAUDE.md "plan-enumerated destructive calls are pre-authorized" rule). Absent → today's behaviour (nothing fires; shipping is opt-in).

```json
"post_session": {
  "git": "none | owner | commit | commit-push | commit-push-pr",
  "deploy": "none | <target-name>",
  "deploy_argv": ["explicit", "argv", "vector"],
  "pre_deploy_gates": ["eval-smoke-baseline"],
  "rollback_hint": "<command or note surfaced if this deploy is later invalidated>",
  "skip_if_partial": true,
  "command_failure_mode": "fail-halt | best-effort",
  "kind": "ship-ready | spike",
  "env_allowlist": ["AWS_PROFILE"]
}
```

- **`git`** — `none` (default) / `owner` (the owner commits: no shipping step, the plan tool never commits the session's `touches` files and names them as left for the owner; refused on `parallel_group` members) / `commit` (`/commit-orchestrate`) / `commit-push` (+ `--push-after`) / `commit-push-pr` (+ `/pr create`). Each value expands to ordered, resumable sub-steps (commit → push → pr).
- **`deploy`** — `none` (default) or an **opaque target name** resolved through the project-local registry `.claude/deploy-targets.json` (see `plan-execute/references/shipping-registries.md`). The schema is project-agnostic: example-project's `example-project-ec2` / `example-project-aws` live in example-project's repo, not here. An unknown target → **build-time error**.
- **`deploy_argv`** — escape hatch for non-registry deploys: an explicit argv vector run `shell=False`, with an **allow-listed env** (never inherited `os.environ`). NEVER a shell string. Relative-path executables are rejected.
- **`pre_deploy_gates`** — gate ids resolved through `.claude/eval-gates.json` (or the skill-bundled `eval-smoke-baseline` default). Each gate has a defined pass/fail contract; a gate failure halts before any deploy.
- **`rollback_hint`** — **mandatory for any deploy-bearing session.** Surfaced on a later-invalidation halt so the operator has a starting point. Rollback execution itself stays manual.
- **`skip_if_partial`** — if true, ALL shipping is skipped unless the closeout `result` is `DONE`.
- **`command_failure_mode`** — `fail-halt` (default for deploy; non-zero exit halts) or `best-effort` (10s timeout, exit ignored, never blocks — fire-and-forget hooks only).
- **`kind`** — `ship-ready` (recommended `git: commit-push`) or `spike` (recommend `commit` or `none` — pushing throwaway commits pollutes shared history). Steers the authoring default; the skill never auto-fills.

**Top-level `phases` (optional) + per-session `phase` — phase-default shipping:**

```json
"phases": [
  { "id": "p1", "phase_closer": { "git": "commit-push-pr", "deploy": "example-project-ec2",
      "pre_deploy_gates": ["eval-smoke-baseline"], "rollback_hint": "…",
      "require_human_checkpoint": false } }
]
```

A `phase_closer` is a `post_session` shape plus `require_human_checkpoint` (a phase-level checkpoint that ALWAYS outranks shipping). A session sets `"phase": "p1"` to inherit that phase's `phase_closer` as defaults; its own `post_session` overrides per key. Resolution happens at **build time** — `/plan-execute` reads the already-merged block and never re-merges. **Prefer authoring deploy-bearing sessions at phase end**, after the gates that would invalidate the deploy have passed.

### Changelog — relation to ADR-027

This `post_session` shape **extends** the per-session pattern ADR-027 introduced (example-project). Additions over ADR-027: the `deploy:` enum with a project-detection guard, the `deploy_argv` escape hatch with `command_failure_mode`, first-class `pre_deploy_gates`, `skip_if_partial`, and phase-level `phase_closer` inheritance. Schema evolution is **additive** — ADR-027-shaped manifests remain valid input. Do not author a competing ADR; cite ADR-027.

### Review sizing

The builder checks the distinct paths from each session and all members of its integration group.
The December 2026 audit found one integration with three declared paths that sent 49 files for review.
The preview reports estimates. The runner checks actual paths before review.
Python tests named `test_*.py` or `*_test.py` count toward the total file limit even beside the source.
They do not count toward the production limit. All review gates still apply.
For work in another repository, use the paths under its existing `dispatch.codex_shell.writable_roots`.
The preview only reads declarations. It cannot grant access.

- [ ] Run `python3 ~/.claude/skills/plan-builder/scripts/session_size_lint.py <spec.json>`. Check missing paths and repeated reviews.
- [ ] A session that freezes a design record or contract and also runs a long proof is two sessions. The first writes the record and passes its review gate; the proof session depends on it. The build refuses the mix in a new session unless `review_size_reason` says why.
- [ ] For an oversized session, separate independent changes. Keep each suggested batch in dependency order.
- [ ] Give each batch a distinct group and integration. Depend on the previous integration before starting the next batch.
- [ ] Keep all required member checks. Keep the original combined tests, evidence and owner checkpoints at the final integration.
- [ ] For an existing combined review, set `review_from` on the final integration to the first integration session ID. Keep `review_scope` empty. The runner uses that earlier recorded base for every final review gate. It refuses to merge if the base is missing or outside the current history. Keep a `review_size_reason` for a required wide final check. Never claim a smaller review by dropping earlier batches.
- [ ] Compare the new dependencies, scope, limits and checks with the original. Repeat hardening after the graph changes.

The builder requires a split for new oversized sessions unless the session has a nonempty `review_size_reason`.
Explain why the changes must stay together and how to verify them. For an automatic integration, declare it explicitly to add this reason.
This technical decision needs no owner approval within the approved scope and limits. It never removes a check.
Existing session IDs retain their previous build behavior. Do not rewrite an active plan.
When a rebuild with `--preserve-state` adds sessions for the same items, the builder retains the original action and time limits.
It records the earlier session count in `auto_overrides.budget_session_count` and keeps any smaller limit.

### Parallel groups — the frozen contract, and what the builder does about it

The authority is `../plan-execute/references/parallel-group-contract.md` (contract **v1**,
FROZEN 2026-08-12). It changes by decision, never by drift from an implementation that found it
inconvenient; this section says what plan-builder *does*, not what the rules *are*.

**The interview question** (SKILL.md → "Parallelism"): *"which of these sessions could run at the
same time, if they couldn't conflict?"* Then: freeze shared interfaces in an early sequential
session, fan out file-disjoint consumers, name the integration point, and ask for `touches` on
every write-heavy item.

**Enforced at build time** — `validate_spec()` calls the SAME checker `/plan-execute` calls at
dispatch (`skills/plan-execute/scripts/parallel_contract.py`), so the two gates cannot drift.
On a spec that opts in (`"plan_schema_version": >= 3`) each of these is a **build error**:

| Rule | What is refused |
|---|---|
| §1 | a `parallel_group` present but not a non-empty string; a half-isolated group |
| R1 | members of one group with different `depends_on` sets (**every** version, ungated) |
| M1 | a member declaring `post_session.git` other than `none` — shipping is the group's act |
| M2 | a member item whose `touches` names a dependency manifest or lockfile |
| M2a | a member item with **no `touches`** — fails closed, because M2 and M5 are computed from it |
| M3 | `dispatch.isolation` with any value but `"worktree"`, or a mechanism this build can't honour |
| M5 | overlapping writes between members — refused on a shared tree, a warning under isolation |
| §3 | zero (isolated) or two integration sessions; one that misses a member or a member's gate |

Below the opt-in version the same problems are **printed as warnings** naming the rule, never
refused: `validate_spec()` is shared plumbing (`plan_mutate` re-validates the spec of every LIVE
plan on each add/amend/retire), and measured, enforcing unconditionally would have
stranded 5 of this repo's 10 existing plans on rules their manifests are grandfathered out of.

**Emitted into `manifest.json`** — `items[].touches` (the M2a/M2/M5 input; before this, 307
manifest items in this repo carried it 0 times, so both tree-protecting rules were keyed on a
field that was never written), plus `dispatch.isolation` and `dispatch.integrates_group`, each
only when declared.

**The integration session is auto-emitted** for every **worktree-isolated** group with no
author-written integrator (`synthesize_integration_sessions`, idempotent under `--rebuild`):
`depends_on` every member, `verify.gates` = the union of the members' gates, one
`post_session.git: "commit"`, `model: Opus` / `reasoning: high` / `task_class: agentic_build`, and
a prompt carrying the §3 merge protocol — baseline `HEAD` + dirty state first, containment check
(it is advisory, so it must be *checked*), confirm the base ref, merge producer-first, halt loudly
on conflict, run the members' focused tests (plan-execute re-runs the gates after close), then ship. A **shared-tree** group is NOT
auto-emitted: §3 makes its integrator optional (a plan that never commits is legitimate) and the
missing one is already a warning; auto-committing on behalf of an author who chose not to ship
would be the worse default.

**The pure-chain warning** (opted-in specs only, same threshold) — `validate_spec()` computes each session's dependency layer, reports
the max layer width and the serialization ratio (sessions ÷ critical-path length; `1.0` = a pure
chain), and when every layer is one session wide it warns, **naming the file-disjoint session
pairs that could have shared a group**. `serial_reason` (top-level) silences it, and so does a `depends_why` on every link between
file-disjoint sessions. Pair detection
reads `touches` as **paths**: a session whose `touches` is prose, or which owns an item with none,
is treated as conflicting with everything — a false conflict costs one missed suggestion, a false
disjointness costs two agents writing the same file. `python3 scripts/validate_spec.py <spec>`
prints the report on every run.

**The refusal** (`scripts/chain_rule.py`, schema v9+, first build only: the command line into a folder that holds no plan yet, with or without
`--rebuild`; not a `build()` call, not `--dry-run-shipping`, not `plan_mutate`) — in a pure chain, each `depends_on` link between two
file-disjoint sessions needs a `dispatch.depends_why` entry, or the sessions share a
`parallel_group`. The closing acceptance review and integration sessions are exempt. A session
with no paths in `touches` counts as in conflict with all others and is named. A plan with a group
gets a warning that names the file-disjoint sessions that could join it. The code checks that the
named result exists, not that it is needed; the load of the Mac is not a result, because full test
runs go to AWS.

### Session / item IDs (validated, P10)

Both must match `^[a-z][a-z0-9-]{1,63}$` — a lowercase letter first, then lowercase letters / digits / hyphens, 2–64 chars. No underscores, no uppercase, no Windows-reserved names (`con`, `prn`, `nul`, `lpt0`–`lpt9`, …). IDs become filenames (`sessions/<id>.prompt.md`) so they must be filesystem-safe.

### Statuses (8)

`TODO` · `DOING` (subagent in-flight) · `DONE` · `PARTIAL` (some items done, needs continuation) · `AWAITS_REVIEW` (human checkpoint) · `BLOCKED` · `DEFERRED` · `WONTFIX`. The orchestrator sets `DOING`/`DONE`/`PARTIAL`/`BLOCKED`/`AWAITS_REVIEW`; `DEFERRED`/`WONTFIX` are terminal and skipped.

### Authoring guidance

When interviewing the user, the highest-leverage fields to draft *for them* are `human_summary` and `deliverable` — these turn the plan from "a list of tickets" into "a story the principal can follow at a glance." The author rarely volunteers them, but Claude can draft both from the title and existing description and ask the user to refine.

Bias toward writing `human_summary` in the voice of someone explaining the work to a peer in the hallway — short, concrete, no jargon-for-jargon's-sake. Save acronyms, code, file paths and dev steps for `agent_instructions` and `description`, where they belong.

When ordering items within a session prompt or a category, lead with the decisions most likely to change — data-model shapes, type interfaces, user-facing behavior — and put mechanical work (renames, formatting, boilerplate wiring) last. Steer any such judgment call onto `tweak_likelihood` + `alternatives` (see "Decision hotspots" above) rather than leaving it implicit, so it surfaces in the hotspots section instead of getting buried in execution order.

### Infographics

See `infographic-templates.md` for descriptions and which template fits which plan archetype.
