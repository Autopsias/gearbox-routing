# Fixture: prd

Input for one headless run of the prd mode. Each input sits under a heading with its template id; `run_fixture.sh --template prd` passes only that section.

## prd

Problem and users: North-region field technicians lose time driving between three warehouses looking for spare parts before jobs. Warehouse clerks currently track stock counts on paper forms. When this works, a technician checks a phone before leaving the depot and the first warehouse they drive to holds the part. This is an internal team tool with no external customers or regulation; target completion is 2027-03-31.

OKRs and confirmed ask:
- OKR-1: First-stop part hit rate (unit: parts of 10) — Today: unknown (open question), Passable: 8, Good: 9, Excellent: 10. Measured by a monthly 10-part spot check run by the depot manager. Counter-metric: technician depot departure time must not increase.
- OKR-2: Clerk stock count update time (unit: seconds) — Today: 300, Passable: 60, Good: 45, Excellent: 30. Measured by timed observation of clerk count updates on a phone. Counter-metric: weekly stock discrepancy count must not rise.
- Confirmed ask ASK-1: Approve 6 weeks of internal engineering capacity for the north-region pilot — owner: Operations Director — by: 2027-01-15.

Scope and non-goals:
- Now: North-region technician phone lookup across three warehouses, and warehouse clerk phone stock count updates.
- Later: South-region rollout after north-region pilot validation.
- Never: Automated supplier purchase ordering or vendor billing.

Invariants:
- INV-1: Pass if every lookup result shows only warehouses with positive on-hand stock for the queried part; fail if a zero-stock warehouse is shown as available.
- INV-2: Pass if a clerk phone update changes the shared stock count directly with zero paper re-entry; fail if manual transcription is required.

Shared nouns and seams:
- Part: spare item keyed by uppercase part number.
- Warehouse: one of the three north-region stock sites.
- Stock Count: current on-hand quantity of one Part at one Warehouse.
- Depot: dispatch site where technicians check stock before leaving.
- Seam: clerk stock updates write the same shared Stock Count record that technician lookups read.

Journeys:
- UJ-1: A field technician looks up a part number on a phone before leaving the depot, sees which warehouse holds stock, and drives directly there (check: in a 10-part test, the shown warehouse holds the part every time).
- UJ-2: A warehouse clerk updates a part count on a phone in under 60 seconds with no paper form (check: a clerk performs the update live in front of the team lead).

Epic map (build order):
- E01: Technician part lookup across the three north warehouses. Saved for this epic: phone search layout and weak-signal handling at the depot.
- E02: Warehouse clerk stock count update. Saved for this epic: large touch buttons because clerks wear thick gloves.

Deferred decisions and risks:
- Deferred decision: Database product selection — trigger: before E01 implementation begins — owner: tech lead.
- Deferred decision: How count changes reach the lookup view — trigger: architecture phase — owner: tech lead.
- Risk: Weak mobile reception inside depot bays — trigger: north-region field pilot — owner: depot manager.
