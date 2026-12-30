# Fixture: prd-epic

Input for one headless run of the `prd-epic` mode. Each input sits under a heading with its template id; `run_fixture.sh --template prd-epic` passes only that section.

## prd-epic

Parent PRD: `docs/spec/prd.md` (Lab sample location PRD), Epic `E01` — Sample Label Scanning and Custody Handoff.
Inherited goals: every sample is visible on one screen with its current station and holder, and no sample sits untouched past the end of the next working day.
Epic non-goals: reporting test results to customers, billing integration, or replacing the existing label printer.
Primary journey (`E01-UJ-1`): a lab technician picks up a sample at Intake, Prep, or Analysis, scans the Code 128 label on the station tablet, and sees a green confirmation showing station, staff name, and timestamp. If the label is damaged, the technician enters the sample ID manually and the item is flagged for supervisor check. Supervisors can override a mis-scan; technicians can only append scans.
Lifecycle states: `Intake`, `Prep`, `Analysis`, `Completed`, and `Quarantined` (when a label is unreadable or mismatched).
Failure modes: duplicate scan within 60 seconds is ignored with an "already logged" notice; tablet Wi-Fi outage queues scans locally and syncs with original timestamps once back online; unknown staff badge blocks the scan and prompts a badge check.
Instrumentation: emit `sample_scan_recorded`, `sample_manual_fallback_used`, and `sample_offline_sync_completed` events; the lab manager reviews scan latency (target under 3 seconds) and manual-fallback rate (Passable 5%, Good 2%, Excellent under 1%) every Monday at 08:30.
Seams: read-only Code 128 barcode contract with the existing Zebra label printer (owned by Lab Ops) and read-only daily badge-to-name lookup from the IT staff directory (fallback: cached badge list on each tablet).
Product specifics: tablets are used with lab gloves (tap targets at least 48 px) and camera barcode OCR requires at least 98% accuracy to ship, rolling back to manual entry below 95% or on a 2-second scan timeout.
