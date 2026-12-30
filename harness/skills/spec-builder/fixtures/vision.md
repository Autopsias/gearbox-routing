# Fixture: vision

Input for one headless run of the vision mode. Each input sits under a heading with its template id; `run_fixture.sh --template vision` passes only that section.

## vision

The project is the spare-parts finder for the field technicians of the north region.
It tells a technician, on a phone and before leaving the depot, which of the three warehouses holds a part.
The owner is the head of the small team that runs it; the twelve technicians are its only users.
The record of past changes, as the owner listed them:
- Merged: show the stock count of each warehouse next to the part name.
- Merged: refuse to show a count that is older than the last warehouse update, and say so on the screen.
- Merged: let a technician report a wrong count with one tap.
- Refused: ordering parts from suppliers inside the tool, because the purchasing team owns that.
- Refused: opening the tool to the south region, because it uses a different stock system.
- Refused: a ranking of technicians by how often they report wrong counts.
The owner says the tool should stay small and should never guess a count.
