> **`harness/` is an export — do not edit it here.** It is generated from a
> private source repo (`<your-org>/<your-private-harness>`); an edit made in
> `harness/` is lost at the next export. Change the source, then re-run the
> export (`docs/HARNESS.md` §The three tiers). Everything else in this repo —
> `claude/`, the docs, `install.sh`, `scripts/` — is maintained here. When an
> export changes `harness/`, run `pytest scripts/test_docs.py -q` and
> update the module cards in `docs/modules/`.

<!-- BEGIN ROUTING -->
## Task routing — classify before you start

Classify the task, set the tier. Authority: `claude/model-routing.yaml`
(v2.10.0, active_provider=anthropic).

| Class | Cues | Resolved tier |
|---|---|---|
| mechanical | rename/format · codemod · doc edit | claude-haiku-5-5 · low |
| standard_build | CRUD · wiring · templated feature · scaffold | claude-sonnet-5-6 · medium |
| agentic_build | multi-file · integration · non-obvious debug | claude-sonnet-5-6 · high |
| deep_reasoning | architecture · security · ambiguous · hard root-cause | claude-opus-5-6 · high |
| linchpin | one-shot irreversible · plan-foundational call | claude-opus-5-6 · high |

- **Effort = default + escalation, not a ceiling** — never a floor on judgement work.
- **Fan-out pins an explicit tier** — never the frontier tier across N agents (see `fanout_policy`).
- **Escalate on evidence:** after 2 failures at one root cause, raise effort → advisor → tier → apex model (if declared) → second-model peer.
- **Main session advisory:** `main_session.advisory_default_tier`/`_effort` — recommend `/model`/`/effort` on mismatch; cannot self-switch.
- **Routing receipt:** after delegate/escalate, log a one-liner (class → resolved tier) to `claude/evals/routing/MISROUTES.md` on any mismatch.
<!-- END ROUTING -->

## Verify

- `bash scripts/check.sh` runs every check CI runs on the code: routing guard,
  ruff, mypy, unit tests, the fast portable `harness/` suites, the dashboard
  `node` test and the repo inventory.
- Tools: `ruff`, `mypy`, `pytest`, `pytest-xdist` (the `dev` extra in
  `pyproject.toml`); `node` is optional outside CI.

## Commit messages here carry no trailers

**This repo is a repo-local exception to the global commit convention: no
`Claude-Session:` trailer, no session URL, no `Co-Authored-By:` trailer, on any
commit.** It is public — a session URL is a private-tier identifier and a
co-author line discloses which model wrote the change, and a commit message is
published irreversibly. Write subject + body (what changed and why) and nothing
else; provenance here is the `harness/SYNCED-FROM` stamp — export date and
pipeline version only, never a source-repo revision (`scripts/README.md`
§Provenance).

Enforced structurally, both directions: `.githooks/commit-msg` refuses to create
such a commit, `.githooks/pre-push` refuses to push one. Enable both once per
clone with `git config core.hooksPath .githooks` — an unwired clone has no gate,
and **CI cannot substitute**: it runs structural checks only and never scans for
confidential identifiers. See `GENERICIZATION.md`.
