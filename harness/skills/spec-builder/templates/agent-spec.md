---
template: agent-spec
version: "1.0"
purpose: One short spec for one feature that a coding agent will build, for the owner and the agent, so the agent can start without asking.
not_for: A whole product or a multi-session plan; for those use the prd template and then /plan-builder.
stance: Ask only what changes scope, security or what the user experiences. Push hardest on the check that shows the feature works. Never ask about what the agent can read in the code.
inputs: what the user can do afterwards; what the feature must not touch; any data, permission or secret involved; how the owner will see it works
order: [feature, user-sees, limits, check, "security?"]
length: one page
done_when: A coding agent can build the feature, stay inside its limits and prove it works, without asking the owner anything.
---
# {title}

## Feature
<!-- stance: Ask what the user can do afterwards that they could not before. One feature only; split if there are two. -->
<!-- done when: One or two sentences say what changes for the user, with no code in them. -->

## User sees
<!-- stance: Ask what the user sees, reads or clicks, including the failure case. -->
<!-- done when: The visible behaviour is listed, including what happens when it fails. -->

## Limits
<!-- stance: Ask what the agent must not change, add or delete. Push once for a second limit. -->
<!-- done when: At least one limit is named, or the owner said there is none. -->

## Check
<!-- stance: Push hardest here. Ask for one action that shows the feature works and that the agent can run. -->
<!-- done when: One observable check is named, and a figure only where the owner gave one. -->

## Security
<!-- stance: Ask whether the feature touches data, permissions, money or secrets; skip it when it does not. -->
<!-- done when: Each risk is one line the owner agreed to, or the section is declined. -->
<!-- optional: offer when the feature reads or writes personal data, access rights or credentials. -->
