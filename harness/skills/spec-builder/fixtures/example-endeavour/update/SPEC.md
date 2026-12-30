---
endeavour: Lab sample location
folder: "."
updated: 2026-11-21
log: docs/spec/log.md
documents: [docs/spec/brief.md, docs/spec/prd.md]
---
# Lab sample location — specification

## Outcome
Anyone in the lab can see on one screen where every sample is and who has it. [L10]
No sample sits untouched past the end of the next working day, where a touch is staff scanning the sample's label at a work place, and it shows on the same screen. [L10] [L11]

## Requirements
- R1: Staff scan a sample's label at each work place to record the hand-off — shown by: five test samples scanned through the three work places each show at the right place on the screen [L12]
- R2: Anyone can open one screen and see every sample, where it is and who has it — shown by: five test samples scanned through the three work places each show at the right place on the screen, each with the name of the person who scanned it [L14]
- R3: A list at 07:30 shows the samples that have not moved since the previous working day — shown by: a test sample left alone overnight is on the list the next morning [L23]
- R4: Each sample has a history saying who handled it and when, for the accreditation audit — shown by: the printed history of a test sample scanned through all three work places lists each scan with the name of the person and the date and time [L17]

## Boundaries
- Out: reporting results to customers [L19]
- Out: dealing with the billing system [L19]

## Shared decisions
[OPEN]

## Open questions
- OQ4: Does the 07:30 list (R3) show samples untouched since the previous working day, or only those past the end of the next working day? The two lines are not the same limit. — not blocking
- OQ5: What is the exact date of the accreditation audit? The deadline is only "autumn of next year". — not blocking
- OQ6: Does the auditor require more of the printed history (R4) than who and when, such as how long records are kept? — not blocking
- OQ8: A scan records only who scanned a sample last, so is that enough for R2's "who has it" between scans? — not blocking
- OQ7: For the architecture step: how a person is identified on a shared tablet, where the 08:00 list appears and who gets it, which days count as working days, and what happens to finished samples. — not blocking

## Plans
- P1: Scanning and the screen — covers: R1, R2 — status: thin [L21]
- P2: Overdue list and history — covers: R3, R4 — status: thin [L21]

## Results
- R1: ACHIEVED — 2026-11-21 — /tmp/example/plan-build — evidence: /tmp/example/plan-build (scan of 5 test samples through intake, prep, analysis: 5 of 5 show at the right work place; PASS)
- R2: NEVER CHECKED — 2026-11-21 — /tmp/example/plan-build — evidence: no check ran against R2; the only evidence file is the R1 scan check
