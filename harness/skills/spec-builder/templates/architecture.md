---
template: architecture
version: "2.0"
purpose: One document that records the system topology, seams, and technical decisions two or more plans of an endeavour must share, for the owner and every planner who builds a part of it.
not_for: A decision that only one plan makes (it stays in that plan), a product requirement (use the prd template), or screen-level interaction flows (use the experience template).
stance: Draw each shared decision out of the owner before proposing options. Record a decision only if two plans could choose incompatible approaches. Pair shared decisions with clear C4 Context/Container and data-flow Mermaid diagrams so planners share one mental model of boundaries and seams.
inputs: what the owner already decided or is bound to (platform, vendor, rule, team skill); which systems, containers, and external seams exist or are planned; primary data flows; what must not change later; any limit of time, cost, or law
order: [design-paradigm, system-diagrams-and-seams, decisions, "conventions?", "stack?", "structural-seed?", requirements-to-parts, "deferred?"]
length: two to three pages by default; up to five pages when stakes involve money, regulation, or several teams
done_when: A planner of any one part can read the diagrams, seams, and D<n> rules and make no choice that clashes with another part, and every requirement id of SPEC.md maps to a part.
---
# {title}

## Design paradigm
<!-- stance: Ask the owner to state in one sentence how the parts fit together (single service, web app and shared store, event pipeline, modular CLI). Offer two concrete shapes only after the owner has tried. -->
<!-- done when: One or two sentences name the overall architectural shape, each backed by the owner or accepted by the owner. -->

## System diagrams and seams
<!-- stance: Capture the system boundary and major containers in one C4 Context/Container Mermaid diagram, add one Mermaid data-flow diagram for the core read/write path, and list every cross-part or external seam (producer, consumer, contract, and failure boundary). Keep diagrams grounded in owner or source facts; mark inferred links as open questions or assumptions without digits. -->
<!-- done when: Two non-empty Mermaid diagrams (C4 Context/Container and primary data flow) plus an explicit seams list or table describe every cross-part boundary, with all statement lines carrying provenance markers. -->

## Decisions
<!-- stance: Take one decision at a time. State every real option, including doing nothing, and make the strongest case for each option not chosen before the owner rules it out. Then record the rule. Drop any decision that one plan alone could make. Record decisions, not lengthy rationale. -->
<!-- done when: Each decision is one line with a D<n> id, the rule, what it binds, what clash it prevents, and a log marker; any decision already in docs/adr is cited rather than repeated. -->

## Conventions
<!-- stance: Ask only for conventions that two plans would otherwise write differently (naming, error envelope, wire format, file layout). Accept a short list. -->
<!-- done when: Each convention is one line the owner agreed to, or the section is declined. -->
<!-- optional: offer when two or more plans will write code or data in the same place. Not offered: keep the heading at the close with one line `Not offered. [ASSUMPTION]`. -->

## Stack
<!-- stance: Ask for each tool, language, and service: its name, its version, and in one line why it is there. A version or a reason that the owner does not know becomes an OQ<n> line, never a guess. -->
<!-- done when: A table gives each item a name, a version, one line on why it is there, and a source, or an open question. No item is there without a reason. -->
<!-- optional: offer when the endeavour chooses tools, languages, or services. Not offered: keep the heading at the close with one line `Not offered. [ASSUMPTION]`. -->

## Structural seed
<!-- stance: Ask for the top-level folders, modules, or services and what each owns. Stop at the first level; deeper layout belongs to individual plans. -->
<!-- done when: Each part is one line naming the part and its sole owner responsibility, with no overlapping ownership. -->
<!-- optional: offer when no code exists yet and more than one plan will create parts. Not offered: keep the heading at the close with one line `Not offered. [ASSUMPTION]`. -->

## Requirements to parts
<!-- stance: Walk the requirement ids of SPEC.md one by one and ask which part delivers each. Push on any id with no part and any part that serves no id. -->
<!-- done when: A table maps every requirement id to at least one part, or to an open question. -->

## Deferred
<!-- stance: Ask what the owner chose not to decide yet, and what concrete event or threshold will force the decision. -->
<!-- done when: Each deferred item is one line naming the trigger event that makes it due, or the section is declined. -->
<!-- optional: offer when the owner said "later" about any decision. Not offered: keep the heading at the close with one line `Not offered. [ASSUMPTION]`. -->
