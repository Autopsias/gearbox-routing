---
template: experience
version: "1.0"
purpose: One document that says what the person does and sees on each screen of the product, so a designer, a builder and a tester work from the same picture; the owner's own vision, captured.
not_for: How it looks (colours, type, spacing; use the design template), what must be built (use the prd template) or how the parts fit (use the architecture template).
stance: Draw out the owner's picture, never supply one. Push hardest on the failure path of each flow and on the states a screen shows when nothing is there, when it is loading and when it breaks. Never accept "users" for a person or "intuitive" for a behaviour.
inputs: who uses it and what each one needs to do; the screens or places they imagine; the words the product uses to speak; what must never happen to the person; any picture, mock-up or product the owner points at
order: [needs, surfaces, flows, states, component-behaviour, "voice?", "visual-references?"]
length: three pages by default; five pages when the stakes are money, safety or regulation
done_when: Each stated need is shown on a surface, each surface is reached by a flow with a named person, steps in order and a failure path, each surface has its states, and a builder who was never in the room can say what the person sees at every step.
---
# {title}

## Needs
<!-- stance: Take one need at a time, in the owner's words: what the person must be able to do. Ask which person, and refuse a need that names no one. Cite the requirement id of SPEC.md when one exists. -->
<!-- done when: Each need is one line with a name, the person it serves and the surface that shows it. -->

## Surfaces
<!-- stance: Ask what the person looks at and where they go next, one place at a time. Keep the owner's own words for each place. A surface the owner never mentioned is a proposal, marked as one. -->
<!-- done when: Each surface has a short name, one line on what the person sees and can do there, and the flow that reaches it; no need is left without a surface. -->

## Flows
<!-- stance: Push hardest here. For each flow ask for a named person, then the steps in order, then what goes wrong at the weakest step and what the person sees and does next. Never accept a flow with no failure path. -->
<!-- done when: Each flow names its person, its steps in order (each on a named surface) and one failure path, and reaches at least one surface. -->

## States
<!-- stance: For each surface ask what shows when there is nothing yet, while it loads, when it fails and when it works. Accept "does not apply" only with the reason. -->
<!-- done when: Each surface has its empty, loading, error and success state, or a stated reason that one does not apply. -->

## Component behaviour
<!-- stance: Ask how each repeated element (a button, a list row, a field) behaves when touched, when disabled and when wrong. Name each element once; the design document gives it values. -->
<!-- done when: Each repeated element has a name and its behaviour in each state it can be in. -->

## Voice
<!-- stance: Ask how the product talks: tone, the words it uses for the owner's own things, one message it must never send. Never invent a personality. -->
<!-- done when: Tone is stated in the owner's words and at least one word or phrase to use or avoid is named, or the section is declined. -->
<!-- optional: offer when the product shows text to people, such as messages, labels or errors. -->

## Visual references
<!-- stance: Ask for any picture, mock-up, screenshot or product the owner likes, and what each one settles. When a picture would decide faster than a question, offer to make a mock-up. The documents win over a mock-up. -->
<!-- done when: Each reference has a path or link and one line on what it settles, or the section is declined. -->
<!-- optional: offer when the owner has a picture in mind or a mock-up exists. -->
