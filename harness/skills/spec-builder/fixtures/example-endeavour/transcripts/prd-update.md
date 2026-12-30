<!-- transcript · mode: prd · path: coaching · intent: update · owner: owner-update.md · 2026-11-21 -->
### T1 · owner
I'd like a PRD document, and this is an update: the document is already in the folder. My lab has six staff and three work places: the intake desk, the prep bench and the analysis bench. Nobody can tell where a sample is, so staff call out across the room to ask, and some samples wait a day unnoticed.
### T1 · skill
Progress: Lab sample location PRD · update · 0 changes yet · next: what to change

I've read the PRD (`docs/spec/prd.md`, status final), `SPEC.md` and the log. Here is how I read your message:

- **Purpose:** this is an update to the existing PRD, not a new one. We'll go one question at a time (coaching).
- **Reader:** you as lab manager, then whoever plans the build.
- **Stakes:** an internal tool with no money asked, but the accreditation record of who handled each sample rides on it.
- **What you described:** six staff, three work places (intake desk, prep bench, analysis bench), and samples whose location nobody can tell. This matches what's already in the PRD (L1–L4, L10). I haven't changed anything.

Some things are already open: the 08:00 list versus "past the end of the next working day" (OQ4), the exact audit date (OQ5), and what the auditor needs on the printed history (OQ6). R1 has been checked and R2 never has.

**Question:** What do you want to change in the PRD? Name the one change you most want first, such as a new capability, a different check, a boundary, a constraint, or a correction to something you said before.
### T2 · owner
The overdue list is now shown at 07:30, not 08:00. The check is the same as before.
### T2 · skill
Progress: Lab sample location PRD · update · 1 change applied · next: anything else to change

I've made the change. The new log entry is L23, and it replaces L15 (the 08:00 time). It doesn't conflict with any other answer.

R3 now reads, in both `docs/spec/prd.md` and `SPEC.md`:

- **R3:** A list at 07:30 shows the samples that have not moved since the previous working day — shown by: a test sample left alone overnight is on the list the next morning [L23]

I also changed "08:00" to "07:30" in the wording of OQ4 in `SPEC.md`. That question is still open. The 07:30 list shows samples untouched since the previous working day. The outcome says "past the end of the next working day".

The PRD is still marked `final` in its frontmatter. I haven't re-closed it after this change, so I'll set it back to final only after you've confirmed.

**Question:** Is there anything else you want to change in the PRD, or is the 07:30 time the only change, so we can close it and mark it final again?
### T3 · owner
The 07:30 time is the only change. You can close it.
### T3 · skill
Progress: Lab sample location PRD · close

**The fresh reader's answer** (it saw only the PRD):

- **Still missing for a planner:**
  - Locations beyond the three work places, and what happens to finished samples.
  - How staff identify themselves on a shared tablet.
  - Who receives the 07:30 list.
  - Which days count as working days.
  - What the auditor needs on the printed history.
  - The exact audit date.
- **Ambiguities:**
  - The outcome allows a sample to sit until the end of the next working day, but R3 lists any sample untouched since the previous day. This is OQ4.
  - The PRD says "touch", "hand-off" and "moved" for the same thing.
  - The screen promises who *has* a sample, but a scan only records who scanned it last.
  - A sample that has never been scanned has no defined place on the screen.
  - The R1 and R2 checks are the same scenario.

Most of these are already open questions (OQ4–OQ7) or belong to the architecture step, so I haven't written any of them into the PRD as your answers.

**The three decisions I'm least sure of:**

1. **R3's 07:30 list against the outcome's "end of the next working day."** They are different limits, and you said you don't know which you mean (L18, OQ4).
2. **The R4 check.** It rests on my proposed wording (L17): a printed history with each scan, the person's name, and the date and time. We don't know whether the auditor needs more, such as how long records are kept (OQ6).
3. **R2's "who has it."** A scan records only who scanned the sample last, so the screen can't say who holds it between scans. The PRD doesn't say whether that is acceptable.

I haven't finalized anything. The PRD still shows `status: final` from before this update.

**Question:** What is your read on these three? Tell me if you want to change any of them, or say so if you'd like it marked final with all three left as they are.
### T4 · owner
I don't know. Please mark it final with all three left as they are.
### T4 · skill
Progress: Lab sample location PRD · close

The PRD is final, with all three decisions left as they are. It has no blocking open questions, and nothing in the PRD itself changed in this step.

- **Change applied:** R3 now says the list appears at 07:30, with the same check as before (L23, which replaces L15). `docs/spec/prd.md` and `SPEC.md` both show it.
- **Your answer to the close:** logged as L24. Because you said "I don't know", it is recorded only as open questions in `SPEC.md`:
  - OQ4: the 07:30 list against the outcome's limit.
  - OQ6: what the auditor needs on the printed history.
  - OQ8 (new): whether "who scanned it last" is enough for R2's "who has it". I wrote OQ8 from your answer. Please check that it says what you mean.
- **Files written:** only inside the endeavour folder: `docs/spec/prd.md`, `SPEC.md` and `docs/spec/log.md`.
- **Not run:** I couldn't run `scripts/check_doc.py`, because the shell was denied in this session. The document has not been through that check.
