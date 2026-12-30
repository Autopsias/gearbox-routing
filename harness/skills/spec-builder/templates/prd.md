---
template: prd
version: "2.0"
purpose: One thin initiative PRD that aligns the owner, stakeholders, and downstream planners on the problem, graded OKRs, invariants, shared domain nouns, core journeys, and epic map.
not_for: A short problem framing (use the brief template), deep single-capability functional specs (use prd-epic), shared technical choices (use the architecture template), or session-level build slicing (use /plan-builder).
stance: Keep the initiative layer crisp and verifiable. Push hardest on observable success bands, pass/fail invariants, and clear boundaries. Never accept vague wishes, guessed numbers, or detailed solution design that belongs to a single epic.
inputs: who faces the problem and what breaks today; measurable success bands (Passable, Good, Excellent) with measurement method and counter-metrics; confirmed sponsor or owner ask (ASK-1) if any; what is in now, later, and never; non-negotiable pass/fail invariants; shared terms and seams; core user journeys and build order of epics; the stakes
order: [problem-and-users, okrs, scope-and-non-goals, invariants, shared-nouns-and-seams, journeys, epic-map, deferred-decisions-and-risks]
length: three to five pages by default; up to six pages when stakes involve money, regulation, or several teams
done_when: A planner who was never in the room can read the problem, graded OKR-N targets, INV-N rules, shared nouns and seams, UJ-N journeys, and E01.. epic map, and every capability has its canonical id in SPEC.md.
---
# {title}

## Problem and users
<!-- stance: Draw out who suffers today, what breaks in their daily work, why acting now matters, and what observable state proves the pain is gone. Keep solution details out of this section. -->
<!-- done when: The target users, current failure, urgency, and finished outcome are stated in plain lines backed by log or source markers, with no solution baked in. -->

## OKRs
<!-- stance: Require a Markdown table with exact columns ID, Metric, Unit, Today, Passable, Good, Excellent, and Source where each row has a stable OKR-N id, explicit unit, owner or source baseline (or TBD / OQ<n> if unknown, never guessed), and three graded bands. Ask how each metric is measured and what counter-metric must not degrade. If a confirmed owner or sponsor ask exists, register ASK-N in SPEC.md ## Asks first and cite its ASK-N id here; put unconfirmed asks in Open questions. -->
<!-- done when: The OKR-N table has at least one row with unit and three bands, each OKR-N names its measurement method and counter-metric, any confirmed ask cites its SPEC.md ASK-N id, and no figure is a guess. -->

## Scope and non-goals
<!-- stance: Sort items into three clear buckets: Now (in this initiative), Later (explicitly deferred to a future wave), and Never (permanently out of scope). Push once for at least one concrete non-goal that readers might otherwise assume is included; sync exclusions to SPEC.md Boundaries. -->
<!-- done when: Now, Later, and Never buckets are explicit, at least one exclusion is named (or the owner confirms none), and every line carries a marker. -->

## Invariants
<!-- stance: Ask for hard pass/fail rules (INV-N) that every epic must satisfy without exception (correctness, safety, privacy, latency ceiling, auditability). Reject soft wishes that cannot be tested as pass or fail. Cite SPEC.md requirement ids (R<n>) without defining new ones here. -->
<!-- done when: Every invariant has a stable INV-N id, states a binary pass/fail check, carries no guessed digits, and cites its log or source marker. -->

## Shared nouns and seams
<!-- stance: Name the core domain objects that multiple epics touch in a glossary table, list the seams between systems or teams, and include one Mermaid diagram (erDiagram, stateDiagram-v2, or flowchart) showing how those nouns and seams connect. Stop before internal database schemas. -->
<!-- done when: A glossary table defines the shared nouns, external or cross-epic seams are listed, and one non-empty Mermaid diagram renders their relationships. -->

## Journeys
<!-- stance: Capture the primary end-to-end user journeys as UJ-N entries naming actor, trigger, main steps, and visible end state, citing SPEC.md R<n> ids where capabilities apply. Add one Mermaid flowchart tracing the core journeys without detailing screen layouts. -->
<!-- done when: Each key user path has a UJ-N entry tied to SPEC.md requirement ids where applicable, plus one non-empty Mermaid flowchart. -->

## Epic map
<!-- stance: List the initiative's epics in build order as E01, E02, and so on, each linked to its thin P<n> plan line and covered R<n> ids in SPEC.md. Record any single-epic owner detail under Saved for this epic so it is preserved for /plan-builder or optional prd-epic rather than expanded here. -->
<!-- done when: Every epic has an E0X id in build order, maps to SPEC.md plans and requirements, notes what is Saved for this epic, and leaves story slicing to /plan-builder. -->

## Deferred decisions and risks
<!-- stance: Record product or technical choices deliberately postponed and top delivery risks in a Markdown table naming the item, trigger or gate that forces action, and owner. Add a Mermaid gantt diagram when milestones or decision gates have owner-supplied dates; never invent dates. -->
<!-- done when: A table lists deferred decisions and risks with triggers and owners (or states none confirmed), and any Mermaid gantt uses only owner or source dates. -->
