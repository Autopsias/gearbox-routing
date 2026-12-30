---
template: design
version: "1.0"
purpose: One document that says how the product looks, as named values (colours, type, spacing, components) that a designer and a builder can use without asking, for a person who works with screens.
not_for: What the person does and sees (use the experience template) or what must be built (use the prd template).
stance: Take values from the owner, never invent them. Push hardest on the colour that carries the brand and on one example of each component. When a design system already exists, record only where this product differs from it.
inputs: the design system in use, if any, and where it differs; the brand colours; the typeface and sizes; any corner, spacing or motion rule; one thing the look must never do
order: [overview, colors, typography, layout, "shapes?", components, "dos-and-donts?"]
length: two pages by default; three pages when there is no design system to build on
done_when: Each colour, type style, spacing step and component the experience document names exists here as a named value that came from the owner or a source, and a builder can style every surface without asking.
---
# {title}

## Overview
<!-- stance: Ask what the product should feel like and for whom, in the owner's words. Ask first whether a design system exists; if it does, name it and record only the differences. -->
<!-- done when: The feeling is one or two sentences in the owner's words, and the design system in use is named or the owner has said there is none. -->

## Colors
<!-- stance: Ask for the brand colour first, then the colours for text, background and warning. Never pick a value for the owner; a value nobody gave is an open question. -->
<!-- done when: Each colour is a named value from the owner or a source, in the token block, and at least the primary colour is given or asked as an open question. -->

## Typography
<!-- stance: Ask for the typeface, then sizes for headings, body and labels. A size nobody gave is an open question. -->
<!-- done when: Each text style is a named value with family, size and weight from the owner or a source, or an open question. -->

## Layout
<!-- stance: Ask how tight or loose the layout feels and for any spacing step or screen width the owner fixed. Never default a number. -->
<!-- done when: Each spacing step is a named value from the owner or a source, or an open question. -->

## Shapes
<!-- stance: Ask about corners and borders only if the owner has a rule. Accept "none" quickly. -->
<!-- done when: Each corner or border rule is a named value, or the section is declined. -->
<!-- optional: offer when the owner has a rule about rounding, borders or shadows. -->

## Components
<!-- stance: Take each element the experience document names, one at a time, and ask for its look in the states it can be in. A component the experience document does not name is not added here. -->
<!-- done when: Each component named in the experience document has an entry made of named values, with a variant for each state that looks different. -->

## Dos and donts
<!-- stance: Ask for one thing the look must always do and one thing it must never do. Accept a short list. -->
<!-- done when: Each rule is one line the owner gave, or the section is declined. -->
<!-- optional: offer when the owner has strong rules, such as a brand guide or an accessibility need. -->
