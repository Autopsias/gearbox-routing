---
template: architecture
version: "1.0"
purpose: One document that records the technical decisions two plans of one endeavour must share, for the owner and for every planner who builds a part of it.
not_for: A decision that only one plan makes (it stays in that plan), a requirement (use the prd template) or a screen or a flow (use the experience template).
stance: The value is drawing each decision out of the owner, so ask before proposing. Record a decision only if two plans could make it in two ways that do not fit together. Never accept a decision with no rule, no binding or no clash it prevents.
inputs: what the owner already decided or is bound to (a platform, a vendor, a rule, a team skill); which parts exist or are planned; what must not change later; any limit of time, cost or law
order: [design-paradigm, decisions, "conventions?", "stack?", "structural-seed?", requirements-to-parts, "deferred?"]
length: two pages by default; four pages when the stakes are money, regulation or several teams
done_when: A planner of any one part can read it and make no choice that clashes with another part, and every requirement id of SPEC.md maps to a part.
---
# {title}

## Design paradigm
<!-- stance: Ask the owner to say in one sentence how the parts relate (one program, a few services, a pipeline, an app and a store). Offer two real shapes only after the owner has tried. -->
<!-- done when: One or two sentences name the shape, each from the owner or accepted by the owner. -->

## Decisions
<!-- stance: Take one decision at a time. State every real option, including doing nothing, and make the best case for each option not chosen before the owner rules it out. Then ask for the rule. Drop any decision that one plan alone could make. Decisions, not rationale. -->
<!-- done when: Each decision is one line with an id, the rule, what it binds, what it prevents, and a log marker; a decision already recorded in docs/adr is cited, not repeated. -->

## Conventions
<!-- stance: Ask only for conventions that two plans would otherwise write differently (names, formats, error shape, where files go). Accept a short list. -->
<!-- done when: Each convention is one line the owner agreed to, or the section is declined. -->
<!-- optional: offer when two or more plans will write code or data in the same place. Not offered: keep the heading at the close with one line `Not offered. [ASSUMPTION]`. -->

## Stack
<!-- stance: Ask for names and versions only, never reasons. A version the owner does not know is an open question, never a guess. -->
<!-- done when: Each item is a name and a version the owner or a source gave. -->
<!-- optional: offer when the endeavour chooses tools, languages or services. Not offered: keep the heading at the close with one line `Not offered. [ASSUMPTION]`. -->

## Structural seed
<!-- stance: Ask for the first folders, modules or services and what each owns. Stop at the first level; deeper layout belongs to the plans. -->
<!-- done when: Each part is one line with its name and what it owns, and no part is owned twice. -->
<!-- optional: offer when no code exists yet and more than one plan will create parts. Not offered: keep the heading at the close with one line `Not offered. [ASSUMPTION]`. -->

## Requirements to parts
<!-- stance: Walk the requirement ids of SPEC.md one by one and ask which part delivers each. Push on any id with no part and any part with no id. -->
<!-- done when: A table maps every requirement id to at least one part, or to an open question. -->

## Deferred
<!-- stance: Ask what the owner chose not to decide yet, and what would force the decision. -->
<!-- done when: Each deferred item is one line with the event that makes it due, or the section is declined. -->
<!-- optional: offer when the owner said "later" about any decision. Not offered: keep the heading at the close with one line `Not offered. [ASSUMPTION]`. -->
