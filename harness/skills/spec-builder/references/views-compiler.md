# 4-layer stakeholder views compiler

## Contents
- What it is
- Auto-detected branding
- Close-time selection turn
- Shared storyboard and skill composition
- Layer 2 — FDE HTML Blueprint
- Layer 3 — Business Owner Explainer
- Layer 4 — Senior Executive Pack
- Opt-in Narrated Video
- Cross-layer fidelity gate
- Lightweight semantic double-check (Layers 3 and 4)

## What it is

The views compiler turns settled Layer 1 specification files (`SPEC.md`, `docs/spec/*.md`, and `docs/spec/log.md`) into stakeholder-ready views under `<E>/docs/spec/views/`. Authority: `contract.md` §11.

Layers 2–4 are derived projections of Layer 1. They never invent requirements, figures, scope rules, or asks. Any factual change goes into Layer 1 first (logged in `docs/spec/log.md`), and views re-compile from Layer 1.

## Auto-detected branding

`--brand auto` (the default) resolves brand tokens deterministically from Layer 1 and repository context (`contract.md` §11.2). `northwind` is an example of a house brand. To use your own, change its words and its colours in `scripts/render_tech_blueprint.py`, `scripts/render_control.py`, `scripts/control_parse.py` and `assets/*.css`:

1. **Explicit override:** if the owner passes `--brand`, that value wins:
   - `--brand neutral` forces `neutral` across all layers.
   - `--brand northwind` applies `northwind` corporate brand to Layers 3–4 and maps to `--brand northwind-tech` at the Layer 2 compiler boundary before calling `scripts/render_tech_blueprint.py` (which strictly validates `auto|northwind-tech|neutral`).
   - `--brand northwind-tech` applies `northwind-tech` to Layer 2 (and `northwind` to Layers 3–4 if rendered in the same run).
2. **Auto-detect (`--brand auto`):** inspect the repository path, `SPEC.md`, and `docs/spec/*.md` for Northwind context (`Northwind`, `northwind.example`, or `Internal` classification markers):
   - **Northwind context present:** Layer 2 uses `northwind-tech`; Layers 3–4 use `northwind`; opt-in Video uses `--theme northwind`.
   - **Otherwise:** all layers use `neutral`; opt-in Video uses `--theme neutral`.

State the detected brand in the selection turn so the owner can override it before rendering.

## Close-time selection turn

At Close (when `SPEC.md` and Layer 1 docs are settled, or when invoked directly in `views` mode), ask **once** in a single selection turn which views to compile now. Never run a multi-turn interview.

- **Claude Code / harnesses with question box:** send one `AskUserQuestion` call with `multiSelect: true` and these four options:
  1. **Layer 2 — FDE Blueprint (HTML):** offline self-contained technical architecture blueprint (`docs/spec/views/<slug>-blueprint.html`).
  2. **Layer 3 — Business Explainer (HTML + PDF):** visual stakeholder explainer via `eli5`, printable PDF, and an optional pass with your writing-voice skill.
  3. **Layer 4 — Senior Exec Pack (Brief + Deck):** decision brief plus executive deck carrying Layer 1's confirmed `ASK-1`.
  4. **Narrated Video (opt-in, off by default):** captioned MP4 via `video-creator` (takes minutes to render).
- **Codex / plain-text harnesses:** ask one single plain-text multi-choice prompt listing the same four numbered options (`1` FDE Blueprint, `2` Business Explainer, `3` Senior Exec Pack, `4` Narrated Video — off by default) plus `skip`, letting the owner answer with numbers (for example `1, 3` or `skip`).

If the owner skips views, record the decline in `docs/spec/log.md` (kind `answer`, section `-`) and finish cleanly.

## Shared storyboard and skill composition

Before rendering any chosen view, build one short `storyboard.md` from Layer 1 carrying:
- The endeavour outcome (`SPEC.md ## Outcome`),
- Graded OKR figures (`OKR-<n>` table rows with exact values, units, and bands),
- Pass/fail invariants (`INV-<n>`), boundaries (`Out:`), and blocking open questions (`OQ<n> — blocking`, `E0X-OQ-N — blocking`, and U46 `— owner: <role> — blocks: <target>` / `Blocks:` blocking questions per `contract.md` §4.3),
- The confirmed ask (`ASK-1` from `SPEC.md ## Asks`, verbatim with owner and deadline).

**Make each Layer 3, Layer 4 and video view in its own agent, never in this session.** The text of a skill stays in the session after the view is done, and it comes back after each compaction (2026-12-25: six view skills held about 39,000 tokens, and the session compacted 11 times in 5 hours). Start one agent for each view (`general-purpose`, `model: sonnet`). Its brief names the Layer 1 files, `storyboard.md`, the brand, the output path, the skill to load and the checks to run. It returns the paths, the result of each check and each open point.

- **The owner's approvals stay here.** The agent for the deck stops after its slide map, and the agent for the video stops after its storyline. Ask the owner, then continue the same agent with the answer.
- **Look at each finished view yourself** before you show it to the owner.
- A client without agents loads the skill in the session.

Hand each sibling skill this settled Layer 1 truth and storyboard. **Never duplicate a sibling skill's internal QA rules here** — invoke the skill and let it enforce its own gates (`eli5` Figure QA and two-pass review, `northwindify` layout/E-check/HTML harness checks, `deck-architect` DA-01/DA-03/DA-04 checks, `evidence-map` EM-02 provenance rules, `video-creator` lint and `qa`).

## Layer 2 — FDE HTML Blueprint

Run the deterministic Layer 2 renderer (`contract.md` §11.3):

```bash
python3 skills/spec-builder/scripts/render_tech_blueprint.py \
  --spec <path-to-SPEC.md> \
  --docs <path-to-docs/spec-dir> \
  --out <E>/docs/spec/views/<slug>-blueprint.html \
  --brand <auto|northwind-tech|neutral>
```

Map `--brand northwind` to `--brand northwind-tech` before calling the script. Read what the script prints: each `warning:` line names a part of a diagram that is missing from the page. Correct the Markdown and render again until there is no warning. The rendered HTML carries the frozen `data-spec-id`, `data-spec-section`, `data-structural="true"`, `data-metric-unit`, and `data-metric-level` hooks (`contract.md` §11.4) and obeys the offline standalone diagram parity rules (`contract.md` §11.5).

## Layer 3 — Business Owner Explainer

1. Start the agent of this view. It loads the `eli5` skill with the Layer 1 documents, the shared storyboard, and the business-owner audience.
2. Render `<E>/docs/spec/views/<slug>-explainer.html` and export a printable PDF alongside it (`<slug>-explainer.pdf`, via `skills/tldr/scripts/render.sh pdf` or browser print).
3. Keep `data-spec-id` attributes on rendered OKR, invariant, non-goal, and `ASK-1` blocks where practical so the fidelity gate can anchor checks while allowing plain-language paraphrasing.
4. Apply a writing-voice skill, if you have one, **only** when the owner explicitly asks for the explainer in their personal voice; keep neutral professional register by default.

## Layer 4 — Senior Executive Pack

Layer 4 produces two deliverables from Layer 1: an **executive brief** and a **decision deck**. Each one has its own agent.

### Step 1 — Map Layer 1 into `source-packet.json`

Build `<run-dir>/source-packet.json` (plus `<run-dir>/file-spec.json`) from Layer 1:
- Register Layer 1 files (`SPEC.md`, `docs/spec/*.md`, and any cited `[S<n>]` sources) in `sources[]` with `source_status: "current"`.
- Map every Layer 1 `OKR-<n>` figure, key finding, and cited claim into `claims[]` with its `provenance.supporting` link.
- **Bind `ASK-1` to the confirmed Layer 1 decision record:** create a verified claim record in `source-packet.json` with `id: "ASK-1"`, `provenance.claim` carrying the confirmed `SPEC.md ## Asks` `ASK-1` text (including owner and deadline), `provenance.supporting` pointing to the `SPEC.md ## Asks` (`[L<m>]`) source ID, and `review_status: "verified"`.
- In `file-spec.json`'s `deck_slide_map`, include an explicit **visible Ask slide** (`role: "ask"` / title containing `Ask`) whose `headlines` bind `claim_id: "ASK-1"`.

### Step 2 — Run `deck-architect` DA-01 and pause for human approval

Run `skills/deck-architect/scripts/deck_architecture.py --source-packet <run-dir>/source-packet.json --file-spec <run-dir>/file-spec.json --out <run-dir>` (without `--approve` first).

- **Hard gate:** present the proposed narrative spine and slide map (including the visible `ASK-1` slide) to the owner and **pause deck rendering** until the owner approves (`--approve`).
- **Brief proceeds independently:** do **not** block the executive brief on deck approval. Compile the brief immediately via `tldr` (`brief.md`, `brief.html`, `brief.pdf`, `brief.docx`) and run the fidelity gate on it while waiting for deck sign-off.

### Step 3 — Render the deck (brand-conditional, after human approval)

Re-run `deck_architecture.py` with `--approve` once the owner approves, verify 0 `must-fix` render-blockers, then branch on resolved brand:

- **When `brand=northwind`:**
  - Use `tldr` for the brief and your brand deck skill (Marp Markdown → `.pptx` / `.pdf`, or an interactive `.html` deck), preserving every approved `claim_headline` and the visible `ASK-1` slide verbatim. `northwindify` runs **only** when `brand=northwind`.
- **When `brand=neutral`:**
  - Use `tldr` for the brief.
  - Build the evidence map (**EM-02**) from the approved architecture and source packet:
    ```bash
    python3 skills/evidence-map/scripts/evidence_builder.py \
      --architecture <run-dir>/deck-architecture.json \
      --source-packet <run-dir>/source-packet.json \
      --out <run-dir>
    ```
  - Pass `evidence-map.json` into `render_deck.py` (**DA-03**) so every slide — including the visible `ASK-1` slide — carries its §2.1 speaker-note citation:
    ```bash
    python3 skills/deck-architect/scripts/render_deck.py \
      --architecture <run-dir>/deck-architecture.json \
      --evidence-map <run-dir>/evidence-map.json \
      --out <run-dir> \
      --deck-name <slug>-deck.pptx
    ```
  - **Block delivery on any `must-fix` finding:** inspect `<run-dir>/render-report.json`. If `summary.must_fix_deviations > 0` (or `status == "blocked"`), stop delivery, fix the missing provenance or slide binding in `source-packet.json` / `evidence-map.json`, and re-render until `must_fix_deviations == 0`.

Copy the approved deck to `<E>/docs/spec/views/<slug>-deck.pptx` (or `<slug>-deck.html` for an interactive deck).

## Opt-in Narrated Video

Compile a video **only** when the owner explicitly selects option 4 (off by default). Warn that video rendering takes minutes.

1. Start the agent of this view. It loads `video-creator` and picks `--theme northwind` when resolved brand is `northwind`, else `--theme neutral`.
2. Hand over the Layer 1 brief, shared storyboard, and exact numeric facts (with `caption_replace` entries mapping spelled-out English numbers to Layer 1 figures).
3. Run `video-creator`'s own lint and `qa` steps, then run `check_view_fidelity.py` on the generated captions/transcript.

## Cross-layer fidelity gate

Run `scripts/check_view_fidelity.py` on every rendered view before delivery (`contract.md` §11.3):

```bash
python3 skills/spec-builder/scripts/check_view_fidelity.py \
  --spec <path-to-SPEC.md> \
  --docs <path-to-docs/spec-dir> \
  --view <rendered-view-path> \
  --layer 2|3|4 \
  --format html|text|pptx|pdf-text
```

### Fidelity checker input per format

| View / artifact | `--layer` | `--format` | Input passed to `check_view_fidelity.py` |
|---|---|---|---|
| Layer 2 FDE HTML Blueprint (`.html`) | `2` | `html` | Marked HTML carrying `data-spec-id`, `data-metric-unit`, `data-metric-level`, and `data-structural="true"`. |
| Layer 3 Explainer HTML (`.html`) | `3` | `html` | Marked HTML (prose + optional `data-spec-id` hooks). |
| Layer 3 / Layer 4 Printable PDF (`.pdf`) | `3` or `4` | `pdf-text` | Extracted plain text (`pdftotext` / `pypdf`) checked under `--format pdf-text` with Layer 1 ID mapping preserved. |
| Layer 4 Executive Brief (`.md` / `.html`) | `4` | `text` or `html` | Brief Markdown (`text`) or rendered HTML (`html`). |
| Layer 4 Deck (`.pptx`) | `4` | `pptx` | Rendered `.pptx` directly (script extracts all slide shapes, tables, grouped shapes, and speaker notes via `python-pptx`). |
| Layer 4 Interactive / Marp Deck (`.html` / `.md`) | `4` | `html` or `text` | Rendered HTML (`html`) or Marp Markdown source (`text`). |
| Opt-in Video Captions (`.srt` / `.vtt` / transcript) | `3` or `4` | `text` | Extracted captions/transcript text (spelled-out English number words normalized automatically). |
| Image-only or audio-only claims (embedded PNGs, burned-in infographics, voice-over audio) | — | — | **Delegate review against the final artifact** (inspect rendered PNGs/contact sheets and `video-creator` Whisper transcript; deterministic text extraction cannot verify pixels or waveforms). |

Exit 0 means zero findings; exit 1 blocks delivery until the view (or Layer 1, if Layer 1 was wrong) is fixed and re-checked. Owner-approved exceptions carry `[waive: L<n>]` (Markdown/text/PPTX) or `data-waive-log="L<n>"` / `data-waive-log='L<n>'` (HTML), verified against `docs/spec/log.md` (`contract.md` §11.3).

### Post-compile view scrub (`scrub_views.py`)

Before sharing compiled `.html`, `.md`, `.docx`, or `.pptx` views outside the workspace, run the deterministic scrubber (`contract.md` §11.3):

```bash
python3 skills/spec-builder/scripts/scrub_views.py \
  <E>/docs/spec/views/<rendered-view...> \
  [--deny-file <path>] \
  [--deny <term>]
```

`.pdf` binary scrubbing is out of scope for stdlib v1 — scrub the source HTML/Markdown before exporting to PDF, then verify the extracted PDF text with `check_view_fidelity.py --format pdf-text`.

## Lightweight semantic double-check (Layers 3 and 4)

Because Layer 3 (`eli5`) and Layer 4 (brief and deck) paraphrase Layer 1 for non-technical readers, deterministic checks alone cannot judge analogy accuracy or softened caveats. After `check_view_fidelity.py` exits 0 on a Layer 3 or Layer 4 artifact, run one short semantic double-check (a fresh-reader pass or explicit diff against Layer 1):

1. **Analogies stay bounded:** every analogy states where it breaks and introduces no guarantee Layer 1 does not make.
2. **Caveats and boundaries hold:** paraphrased non-goals, assumptions, and blocking open questions were not softened into promises.
3. **Ask meaning matches:** `ASK-1`'s decision scope, owner, and deadline mean the same thing as `SPEC.md ## Asks`.
