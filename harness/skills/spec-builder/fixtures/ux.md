# Fixture: ux

Input for one headless run of the ux mode. It holds one input, read by both templates (`experience` and `design`); the run writes both documents.

## ux

Our field technicians lose time looking for spare parts in three warehouses. This is the phone screen they use before leaving the depot, and the small screen the warehouse clerks use to keep counts current. It is an internal tool for the north region only; ordering parts is not part of it.

What people do:
- Owner B, a field technician, types a part number or name on his phone and sees which warehouse holds it, and how many.
- If the part is nowhere, he must see that plainly, and see the nearest warehouse that restocks it, so he does not drive for nothing.
- Owner C, a warehouse clerk, opens her warehouse, picks a part and changes its count in two taps. If she is offline she must still be able to save, and the change goes up when the connection returns.

How it should feel: calm and plain, like a tool belt, not an app. The words are "part", "warehouse" and "count". It must never say "oops" or blame the person.

Look: the brand blue is #1F5FBF. Text is #1A1C1E on a white background. A part that is out of stock uses the warning red #B3261E. The typeface is Public Sans; headings are 24px weight 600, body is 16px weight 400. Buttons have 8px rounded corners and a 12px padding; the main button is brand blue with white text. Spacing steps are 8px, 16px and 24px.

No design system exists yet. The owner has no picture or mock-up.
