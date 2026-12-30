# Fixture: architecture

Input for one headless run of the architecture mode. Each input sits under a heading with its template id; `run_fixture.sh --template architecture` passes only that section.

## architecture

The endeavour is an internal phone tool for field technicians to find which of three warehouses holds a spare part, and for clerks to update counts. North region only.
Requirements already agreed in the specification:
- R1: a technician looks a part up on a phone and sees which warehouse holds it.
- R2: a warehouse clerk updates a count in under a minute on a phone, with no paper form.
Two plans: P1 builds the part lookup, P2 builds the clerk's count update. They share one stock record.
Decided by the owner: one small web app that works on a phone browser, no app store; part counts live in one shared table that both plans read and write; the part number is the only key and is written in capitals.
The owner has not decided how a count change reaches the lookup view, or which database product to use.
