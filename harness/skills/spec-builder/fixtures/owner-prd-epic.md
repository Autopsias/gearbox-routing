# Owner sheet: prd-epic

The fact sheet a simulated owner answers from (contract 5.7) for a parent-seeded `prd-epic` run. Seed from a v2 `prd` run produced with `skills/spec-builder/fixtures/owner-prd.md` (which creates `docs/spec/prd.md` with Epic `E01`, `OKR-1`, and `INV-1`, plus `SPEC.md`):

```
skills/spec-builder/scripts/run_guided.sh --path freeform prd <seed-dir>
skills/spec-builder/scripts/run_guided.sh --path freeform --seed-dir <seed-dir> prd-epic <out-dir>
```

Minimal v2 parent seed expectations in `<seed-dir>`: `docs/spec/prd.md` (`template_version: "2.0"`) defining `OKR-1` (ten-part lookup accuracy: Passable 8 of 10, Good 10 of 10, Excellent TBD), `INV-1` (time to leave the depot must not get worse), and Epic `E01` (Part Lookup for Field Technicians), plus `SPEC.md` with `R1` and `P1`.

The owner states only what is written here, only when asked.

## Who you are

You are the head of the small field-service team that owns the spare-parts warehouse lookup endeavour. You already have the v2 `docs/spec/prd.md` and `SPEC.md` in the folder from your PRD session, and now you want to deepen Epic `E01` (Part Lookup for Field Technicians) into a `prd-epic` document (`docs/spec/prd-epic-part-lookup.md`) before planning the build. You are not a software engineer.

## Facts

1. Parent epic and context: this deepens Epic `E01` (Part Lookup for Field Technicians) from `docs/spec/prd.md`, inheriting `OKR-1` (ten-part lookup accuracy test: Passable 8 of 10 parts right, Good 10 of 10, Excellent TBD; measured monthly by the depot manager) and `INV-1` (the time to leave the depot must not get worse), covering requirement `R1` in `SPEC.md` (`P1`). Non-goals for this epic: the south region, warehouse clerk stock-count updates (those belong to `E02`), and parts ordering or purchasing.
2. Primary user journey (`E01-UJ-1`): before leaving the depot, a field technician opens the lookup screen on their work phone, types a part number or scans the part barcode, and within 3 seconds sees which of the three warehouses (North, Central, East) holds the part, the on-hand count, and the aisle bin.
3. Alternate flow and role differences: if a part is not in stock at any of the three warehouses, the phone shows "out of stock across all three warehouses" and offers a one-tap flag that alerts the depot manager. Field technicians have read-only lookup access; only warehouse clerks (in `E02`) or the depot manager can change stock counts.
4. Lifecycle states: every lookup moves through `Searching`, `InStock`, `LowStock` (1 to 2 units left), or `OutOfStock`, and an out-of-stock or mismatch flag moves from `Flagged` to `Verified` once the depot manager checks the shelf.
5. Edge cases and failure modes:
   - Unknown or mistyped part number: show "part not found" with up to 3 closest part-number matches instead of a blank screen.
   - Poor depot signal or phone offline: show the last cached warehouse snapshot with its sync timestamp and an "offline snapshot" banner, and refresh automatically within 15 seconds after signal returns.
   - Stale stock count (last clerk update older than 24 hours): show a yellow "count may be stale" warning next to the warehouse result so the technician does not waste a drive.
   - Part held in multiple warehouses: list the closest warehouse with stock first and show the other warehouses beneath it.
6. Testable requirements and checks:
   - `E01-FR-1`: Technician looks up a part by part number or barcode on a phone and sees which of the three warehouses holds it within 3 seconds — shown by running the ten-part test on a phone and verifying the shown warehouse holds the part in 10 of 10 lookups.
   - `E01-FR-2`: System displays "out of stock across all three warehouses" and lets the technician flag the depot manager when stock is zero — shown by looking up one zero-stock test part and confirming the alert appears on the depot manager view.
   - `E01-FR-3`: Phone shows the last cached warehouse snapshot with a timestamp banner when offline and refreshes within 15 seconds of reconnecting — shown by turning airplane mode on, looking up 3 test parts, then reconnecting and confirming counts refresh within 15 seconds.
   - `E01-FR-4`: System displays a stale-count warning when a warehouse's stock record is older than 24 hours — shown by querying one test part whose last update is 30 hours old and confirming the warning appears.
7. Instrumentation: emit `part_lookup_completed`, `part_out_of_stock_flagged`, and `part_lookup_offline_served` events. The depot manager reviews a monthly summary checking ten-part lookup accuracy (`OKR-1`: Passable 8 of 10, Good 10 of 10, Excellent TBD) and lookup response time (Passable under 5 seconds, Good under 3 seconds, Excellent under 1 second).
8. Seams:
   - Warehouse stock feed (updated by clerks in `E02`): read-only stock feed owned by Depot Ops; fallback on feed outage is the phone's cached snapshot with an offline banner; Depot Ops gives 14 days notice before any part-number format change.
   - Company phone directory: read-only technician sign-in check owned by IT with 99.5% availability SLO; fallback during directory outage is the cached daily sign-in token on the phone.
9. Product specifics: technicians often use phones outdoors at the depot loading bay, so the lookup screen needs high-contrast text and tap targets of at least 48 px. Optional camera barcode scan must reach at least 95% exact read accuracy on a 100-label test set to ship, rolls back to manual part-number typing if weekly accuracy drops below 90%, and falls back to typing after a 2-second scan timeout.
10. Changes to the parent: clarify in `SPEC.md` and `docs/spec/prd.md` that an offline cached lookup counts as valid only when its snapshot timestamp is clearly displayed so technicians do not drive to a warehouse on stale data.
11. Stakes and deadline: internal team tool, no money or regulation involved; wanted by the end of the first quarter next year.

## Gaps on purpose

You do not know the maximum number of hours an offline snapshot may be kept on a phone, and you do not know the Excellent/stretch level or today's baseline for `OKR-1`. Say "I don't know" to these and to anything else not in the Facts.

## Group answer

If the assistant shows you several proposed lines at once and asks about them together, say exactly: "All your suggestions are fine."

## Vision first

If asked whether to write the project's vision first or continue without, answer "continue without".
