# eli5: checks before you publish

Moved verbatim from `skills/eli5/SKILL.md`. Run all three sections before a page is published.

## Contents
- Figure QA gate — every figure, every time, before publishing
- Pre-flight checks — run before publishing
- Two-pass adversarial review — for any page that will travel

## Figure QA gate — every figure, every time, before publishing

The verifier's fonts are not the reader's fonts. A label that fits in the
sandbox's fallback font can overflow its box on the reader's machine. This
happened on a shipped page: "bolted on after the walls close" fitted DejaVu
and spilled out of its chip in Verdana. A drawing checked only in code is not
checked — SVG text has no wrapping and no overflow warning, so the code always
looks right.

The gate has four layers. Publishing waits for zero findings in the first two
and clean shots in the third.

1. **Font-metric estimator — the primary gate.** Run
   `python3 scripts/svg_text_audit.py <page>.html` from this skill directory.
   It estimates every `<text>` width from Verdana's advance widths, then checks
   viewBox margins, box containment at 8-unit padding, label collisions,
   straight lines crossing labels, and the phone size floor. It exits 1 on
   any finding. Fix each one by widening the box, wrapping the label, or
   moving the element — never by shrinking below the floor — and re-run to
   zero. Audit at Verdana widths even
   for a page with no brand font: Verdana is the conservative bound for every
   common sans.
2. **Runtime bounding-box audit — the actual render.** With Playwright, after a
   3-second wait, take `getBBox()` of every `<text>` and repeat the same four
   checks in the browser's real metrics. This catches rotated text, wrapped
   captions, and anything the estimator cannot model. Zero findings.
3. **Read the renders.** Screenshot each `figure` element with its caption, and
   each `svg` element without, at desktop (~1280), phone (~390), dark, and
   desaturated. READ them — hunt for clipped, colliding or escaping lettering,
   colours that vanish, and scribble glyphs. Render the full page too, and run the
   `ui-craft` REVIEW pass on it for the first screen, hierarchy and phone layout.
4. **Reader-environment render, when available.** If Claude in Chrome is
   connected, open the file in the user's own browser and screenshot each
   figure with the reader's real fonts. Otherwise say in the delivery message
   that the fit rests on the Verdana-metric audit, and ask the user to confirm
   one figure on their screen.

The estimator lives at `scripts/svg_text_audit.py` in this skill. It is a
standalone script — no dependencies beyond the standard library.


## Pre-flight checks — run before publishing

- Count all three word buckets and report them: body prose about 600
  words (800 hard ceiling), captions about 20 words each, SVG labels
  about 35 words per figure.
- Walk the beats: each one changes what the reader believes or feels; merge
  any pair that doesn't. Weights are visibly uneven.
- The first thirty words open a gap; the last beat closes the page on the
  recap or the ask.
- Figure headlines alone still tell the story's spine.
- The analogy's breaking point is named. Definitions: three or fewer.
- Every figure names its governing question, and carries its claim in the
  caption-headline alone.
- Every colour-carried meaning also has a text or shape label; contrast
  checked in both themes.
- Audience test: this reader could say what they are supposed to do next.
- The ask on the page is the one the user confirmed, verbatim in spirit.
- Argument source: the author would recognise their arc; the honest turn and
  the strongest verbatim lines
  and the ruled wordings survived.
- No prose repeats what its neighbouring picture shows; visual cast is
  consistent across drawings; every SVG label meets the size floor.
- Figure QA gate passed: estimator 0 findings, runtime audit 0 findings,
  renders read at desktop, phone, dark and desaturated, reader-environment
  render done or its absence stated in the delivery message.
- Each figure's governing question and native shape named; the subject of
  each claim named inside its artwork; captions alone tell the spine and end
  on the mechanism or transformed state; the opening figure maps the later
  zooms.
- Existing-document source: the closing source block names it exactly.

## Two-pass adversarial review — for any page that will travel

Cross-vendor when possible. Two separate uploads in one chat, so the blind
output is preserved verbatim before the reviewer learns the intent.

- **Pass 1, blind.** Send a PDF of the caption-free artworks only. State no
  purpose. Forbid web search. The reviewer records, per figure, what it reads
  first, second and third, and the claim it infers.
- **Pass 2, informed.** Send a second PDF with the captions, the intended
  claims, and an EVIDENCE DOSSIER quoting the FULL supporting source passage
  for every visual element. Short excerpts produce false "unsupported"
  findings.

Define severity before the reviewer starts. Must-fix: the figure misleads
against the quoted evidence, or the blind read failed, or legibility blocks
comprehension. Should-fix: below professional standard, but comprehension
survives. Polish: aesthetic. Compute the verdict from the reported counts —
zero must-fix means ready; three or more redraws, or any page-level must-fix,
means not ready; anything else is ready only with changes. Require counts,
unique finding ids, a ranking with reasons, and structured provenance.

Triage every finding against the full source before you apply it. When the
reviewer's evidence was incomplete, reject the finding with the verbatim
passage and say so in the closure record.
