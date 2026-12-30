# Fixture: small-docs

Input for one headless run of the small-docs mode. Each input sits under a heading with its template id; `run_fixture.sh small-docs <out> --template <id>` passes only that section.

## prototype-plan

We think a technician could scan a shelf label with a phone and see which warehouse holds the part.
Before we build anything we want to know if the scan reads our worn labels.
We would go on if 8 of 10 test labels scan on the first try, and stop if fewer than 5 do.
We will stop after two weeks whatever happens.

## experiment

We believe technicians who see stock levels before leaving the depot make fewer wasted trips.
We will count wasted trips per technician per week from the dispatch log, for four weeks, in the north region.
It is confirmed if wasted trips fall by at least a quarter, and refuted if they fall by less than a tenth.

## agent-spec

Add a "where is it" search box to the spare parts page.
A technician types a part number and sees the warehouse names that hold it, and an empty-state message when none does.
The agent must not change the stock database or the login code.
It works when searching part 4471 shows the north warehouse.

## prfaq

Press release idea: Field technicians can now see which warehouse holds a part before they drive.
The reader is a field technician in the north region.
My strongest doubt is that stock data is out of date by the time they look.
I would drop the idea if the data is more than a day old.
