---
template: prd
template_version: "1.0"
title: Lab sample location PRD
status: final
path: coaching
created: 2026-11-21
updated: 2026-11-21
log: docs/spec/log.md
---
# Lab sample location PRD

## Outcome
Anyone in the lab can see on one screen where every sample is and who has it. [L10]
No sample sits untouched past the end of the next working day, where a touch is staff scanning the sample's label at a work place, and it shows on the same screen. [L10] [L11]

## Capabilities
- R1: Staff scan a sample's label at each work place to record the hand-off — shown by: five test samples scanned through the three work places each show at the right place on the screen [L12]
- R2: Anyone can open one screen and see every sample, where it is and who has it — shown by: five test samples scanned through the three work places each show at the right place on the screen, each with the name of the person who scanned it [L14]
- R3: A list at 08:00 shows the samples that have not moved since the previous working day — shown by: a test sample left alone overnight is on the list the next morning [L15]
- R4: Each sample has a history saying who handled it and when, for the accreditation audit — shown by: the printed history of a test sample scanned through all three work places lists each scan with the name of the person and the date and time [L17]

## Boundaries
It will not report results to customers. [L19]
It will not deal with the billing system. [L19]

## Constraints
It must work with the lab's existing label printer. [L20]
It must work with the three tablets, one at each work place. [L20]
It must be working before the accreditation audit in the autumn of next year. [L20]
