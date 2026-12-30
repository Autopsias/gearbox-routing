# Fixture: business-case

Input for one headless run of the business-case mode. Each input sits under a heading with its template id; `run_fixture.sh --template business-case` passes only that section.

## business-case

Business case for a stock-lookup tool for our field technicians.
Sponsor: Owner A, head of field operations. Decider: the operations budget board, which meets.
Hypothesis: if a technician can see which of the three warehouses holds a part before leaving, wasted trips fall, because today they drive to the wrong warehouse.
Outcome: fewer wasted trips. Today 18 percent of part pickups end at the wrong warehouse (source: dispatch log export, October 2026).
Leading indicator: share of pickups that start with a lookup, read weekly by Owner A from the tool's own usage count.
Scope: lookup across the three warehouses for the north region only. Not in scope: ordering or reserving parts.
First version: read-only lookup. Later, a reservation step, not funded now.
Cost: build 40000 EUR (source: supplier quote of 2026-11-05). Running cost per year: nobody has given a figure yet, and the supplier has not quoted hosting.
Return: each avoided wrong trip saves 35 EUR of travel and time (source: finance cost-per-trip sheet, 2026-09).
We want a decision to fund the first version.
