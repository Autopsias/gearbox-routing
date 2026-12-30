---
template: prd-epic
version: "1.0"
purpose: One document that deepens a single complex capability from the initiative PRD (or standalone) into user journeys, failure rules, testable requirements, telemetry, seams, and domain guardrails for the owner and the build planner.
not_for: Whole-initiative goals and epic mapping (use the prd template), cross-plan system decisions (use the architecture template), or vertical session slicing and coverage matrices (use /plan-builder).
stance: Push hardest on testable edge cases, failure states, and concrete telemetry. Refuse vague journeys, unmeasured success claims, or hidden story-slicing tables.
inputs: which parent PRD epic handle and ID this deepens (or standalone scope); primary actors and core user journey; key failure modes or permission boundaries; how shipped telemetry proves the OKR band; any external seams or AI guardrails
order: [context, journeys-and-flows, failure-modes-rules-and-edge-cases, requirements, instrumentation, "seams?", "product-and-ai-specifics?", "changes-to-parent?"]
length: three pages by default; six pages when the epic has external seams or AI evaluation gates
done_when: A planner who was never in the room can slice the epic into vertical build sessions from its journeys, failure rules, telemetry, and registered E0X-FR-N (or FR-N) IDs in SPEC.md, with no blocking open question left.
---
# {title}

## Context
<!-- stance: Anchor the epic to its parent PRD by handle and epic ID (E0X), inherited OKR bands (OKR-N -> Passable|Good|Excellent), inherited invariants (INV-N), and epic-level non-goals. When standalone (no parent PRD), capture a compact goal, actors, and non-goals instead. Never restate parent prose verbatim. -->
<!-- done when: Parent handle, epic ID, inherited OKR bands, inherited invariants, and epic non-goals are named (or standalone context is settled) with log or source citations. -->

## Journeys and flows
<!-- stance: Walk each primary user journey (E0X-UJ-N when parent-linked, or UJ-N when standalone) step by step: actor, starting state, sequence of beats, value moment, alternate branches, and role differences. When flows branch, include a Mermaid flowchart (see references/mode-prd-epic.md). -->
<!-- done when: Every core journey has actor, entry state, concrete beats, value moment, and alternate paths, plus a Mermaid flowchart whenever the flow branches. -->

## Failure modes, rules and edge cases
<!-- stance: Walk every journey beat to surface validation rules, permission boundaries, empty or error states, concurrency races, and dependency outages. Capture structured failure rows in a Markdown table and include a Mermaid stateDiagram-v2 for any stateful lifecycle (see references/mode-prd-epic.md). -->
<!-- done when: Every journey beat's failure modes, permission checks, and edge cases are recorded in a table with citations, and stateful lifecycles include a Mermaid state diagram. -->

## Requirements
<!-- stance: Distill testable behavioral requirements from the settled journeys and rules (E0X-FR-N when parent-linked, or FR-N when standalone), each linked back to its journey beat and paired with an observable check. Register every settled requirement 1-for-1 in SPEC.md ## Requirements under that exact same ID before writing it here; never add story-slice maps or coverage matrices. -->
<!-- done when: Every settled journey beat and rule maps to a testable E0X-FR-N (or FR-N) requirement with an observable check, mirrored 1-for-1 in SPEC.md with a canonical link and log citation. -->

## Instrumentation
<!-- stance: Specify the production events, metrics, logs, and benchmarks needed to prove which OKR band shipped, plus who reads each signal and on what cadence. Turn any unmeasured metric into a concrete E0X-FR-N (or FR-N) requirement before planning starts. -->
<!-- done when: Every inherited OKR band has named telemetry events or benchmarks, an owner who reads them, and a cadence, with no unmeasured metric left unbacked by a requirement. -->

## Seams
<!-- stance: Define every boundary where this epic exchanges data or control with another epic, team, or external system: contract shape, owner, outage fallback, breaking-change policy, and SLOs. Include a Mermaid sequenceDiagram for multi-party interactions (see references/mode-prd-epic.md). -->
<!-- done when: Each external or cross-epic seam names its contract, owner, fallback, change policy, and SLO, with a Mermaid sequence diagram where parties exchange calls, or the section is declined. -->
<!-- optional: offer when the epic exchanges data or control with another epic, team, or external service. -->

## Product and AI specifics
<!-- stance: Capture domain constraints that shape implementation, especially AI or LLM guardrails, real-output failure modes, ship and rollback evaluation thresholds, and refusal, timeout, or low-confidence fallbacks (or consumer, developer, and hardware constraints when relevant). Never invent threshold figures; log owner answers or open questions. -->
<!-- done when: Applicable AI evaluation thresholds, fallbacks, or domain-specific constraints are settled with citations, or the section is declined. -->
<!-- optional: offer when the epic involves AI or LLM outputs, specialized client surfaces, developer APIs, or hardware constraints. -->

## Changes to parent
<!-- stance: Record any shared noun, invariant, OKR band, sibling epic boundary, or shared decision (D<n>) that epic discovery changed so SPEC.md and the parent PRD stay aligned. Apply confirmed deltas to SPEC.md first, then parent prd.md. -->
<!-- done when: Every parent-level delta discovered during the epic run is logged and applied to SPEC.md and parent prd.md, or the section is declined because no parent change occurred. -->
<!-- optional: offer when a parent docs/spec/prd.md exists and epic discovery surfaced changes to parent scope, nouns, OKRs, invariants, or sibling epics. -->
