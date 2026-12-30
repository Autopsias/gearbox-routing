# Fixture: research

Input for one headless run of the research mode. Each input sits under a heading with its template id; `run_fixture.sh --template research-report` passes only that section. The run has no search tool, so it works in import mode: the report below is the only evidence.

## research-report

Decision: should the technicians' stock lookup read the warehouse system's own export, or wait for a live interface? The operations lead decides, this month.
Size: quick.
Imported report, titled "Warehouse system export options", from the vendor's support desk, dated 2026-10-14:
- The system writes a full stock export to a shared folder every night at 02:00.
- A live interface is on the vendor's roadmap but has no release date.
- The export lists each part with its warehouse code and the count on hand at 02:00.
- A support engineer says that hourly exports are possible but the vendor has not tested them on a catalogue of this size.
The owner has no figure for the catalogue size.
