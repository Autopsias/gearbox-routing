---
name: state-machine-audit
description: Audits a repo for implicit state machines (a lifecycle that lives in scattered status strings, flags, exit codes, NULLs or timestamps instead of one named state type), shows each one as today versus explicit, measures the impact of each proposed change BEFORE any recommendation (live fault today, code touched, tests, readers of the changed words, production data, alerts, deploy route, undo), and ends with one visual HTML page and a pick card of at most three options. Use when the user says "find implicit state machines", "audit the status fields", "where does state hide in this repo", "make the lifecycle explicit", "state machine audit", "why are there two words for done", or asks which hidden lifecycles are worth making explicit. Not for a general architecture review (improve-codebase-architecture), a repo health score (repo-health), or one bug that involves a status field (diagnose).
---

# State machine audit

A state machine is a list of named states and the legal moves between them. Most repos
hold several that nobody wrote down. This skill finds them, draws each one as it is today
and as it would be when explicit, and then measures what each change would touch.

The measurement is the point. On the run this skill comes from, a first
ranking built from code comments was reversed for three of four candidates once
production was read: two fixed a class of fault that no longer occurred, and one fault
claim was wrong. A before/after picture without the impact reads as a recommendation.
Treat it as a hypothesis until step 6.

## What you deliver

1. One HTML page, few words and large visuals: a summary matrix, then one spread for each
   candidate (today, explicit, impact).
2. A pick card in chat: at most three options, your recommendation, and what happens if
   the user picks nothing.
3. Every correction to your own earlier claims, stated plainly, and a list of what you
   did not check.

## Workflow

Copy this checklist into your working notes and keep it current.

For a narrow question about one change ("is it safe to switch this rule on now?"), run
only steps 4, 6 and 7 for that change and answer in chat. The page is for a full audit.

```
- [ ] 1. Frame: goal in one line, remote fetched, glossary read
- [ ] 2. Sweep: scripts/sweep.py, then read the leads
- [ ] 3. Qualify: keep a candidate only with two or more places and a fault
- [ ] 4. Verify each fault claim end to end
- [ ] 5. Draw today and explicit for each candidate
- [ ] 6. Measure the impact of each change
- [ ] 7. Re-rank, correct, give each candidate a verdict
- [ ] 8. Deliver the page and the pick card
- [ ] 9. Hand off to a plan only after the user picks
```

### 1. Frame

State the goal in one line. Fetch the remote and audit the default branch as the remote
has it, because a local branch can be days behind and nothing warns you. If the repo has
a glossary (`CONTEXT.md`, `docs/contexts/`, a domain README), read the entries for
lifecycles first. Use its words for every state you name, and note each status value
that the code uses and the glossary lacks: that gap is a finding by itself.

### 2. Sweep

Run the bundled sweep from the repo root. It reads tracked files only and prints leads,
never verdicts.

```bash
python3 <skill-dir>/scripts/sweep.py <source dirs> --top 20
```

Read `references/signals.md` for what each of its eight sections means and what to open
next. Point it at source directories. A sweep of the whole tree also reads plan folders
and vendored code, and gives noise.

### 3. Qualify

Keep a candidate only when both hold:

- **Two or more places hold one lifecycle.** Two fields, two stores, a field and an edge,
  an exit code and a ledger word, a flag file and a service manager.
- **A fault exists or can be shown.** A comment that records one, an incident note, a
  contradiction you can count, or a path you can read end to end.

Record two more lists, because they make the page honest: state types the repo already
has (the pattern to copy), and lifecycles you checked and left alone, with the reason.
Four strong candidates beat ten weak ones.

### 4. Verify each fault claim

Before a claim goes on the page, read the path it describes from entry point to store.
For any claim of the form "X reads only Y", list every definition of X first: the same
tool name can exist in two modules, and the one the server registers may not be the one
you opened. Label each claim by its source: counted now, quoted from a comment, read
from the code and not run, or taken from project notes. A number in a comment is
history, not a measurement.

If you can, hand the verification to a fresh agent with the code and the claim, not your
reasoning. An agent that receives your conclusion tends to return it confirmed.

When a candidate has pure (or system-edge-isolatable) Python transition functions, verify the
fault claim directly with `scripts/property_checker.py` (`references/property-checking.md`). It
explores every reachable state of the real functions, enforces boundary values (`values:`) and
postcondition coverage (`pinned:`), and prints a shortest-step counterexample on any failure.

### 5. Draw today and explicit

- **Today:** each place that holds the state, the words it uses, and the fault.
- **Explicit:** the smallest machine that closes the class. Prefer, in this order: a state
  type the repo already has; states the glossary already names; a status derived at read
  time over one stored in the data; report mode over enforcement. Each choice keeps the
  change small and reversible.

End each spread with one real question for the user, with your pick.

### 6. Measure the impact

Do this for every candidate before you recommend anything. `references/impact-measures.md`
has the method for each row.

| Measure | The question |
|---|---|
| Live fault today | Does the fault occur now, in production records or logs? |
| Code touched | Files, sites, and the single choke point if one exists |
| Tests to re-run | Test files that name the words or the module |
| Readers of the words | Scripts, clients, dashboards and other repos, not only the app |
| Production data | Does the change write or migrate data? |
| Alerts and spend | Would it add alerts, or touch a money or safety guard? |
| Deploy route | How each side ships, and if two sides can disagree in between |
| Undo | A revert, or data to restore? |

Build every map of status words from what production returns, not from a search of the
code. Ask before you read production if the session has no standing permission, keep
each read bounded and read-only, and if a read is refused, give the user the exact
command instead of a workaround.

### 7. Re-rank, correct, give a verdict

Give each candidate one verdict:

- **Do now:** the fault occurs today and the change is small or additive.
- **Insurance:** the class is real and dormant. Propose the cheapest form (report mode,
  a glossary entry) and name the trigger that would make it worth more.
- **Park:** the reach of the change is larger than its return. Say what would reopen it.

Where the measurement contradicts something you said earlier, say so first, in one line
for each correction. A reversed ranking is a result, not an embarrassment.

### 8. Deliver the page and the pick card

Start from `assets/page-template.html`. Use the repo's own design tokens when it has
them, and follow the page rules of the artifact or explainer skill the session provides.
Keep each state name as the code spells it, and define each domain term once.

Look at one render of the page before you call it done. A page that nobody rendered
ships with broken diagrams. With a Chrome or Chromium binary on the machine:

```bash
<chrome> --headless=new --hide-scrollbars --window-size=1280,2400 \
  --screenshot=/tmp/audit-desktop.png "file://$PWD/audit.html"
```

Read the screenshot. Check that every arrow ends on a state, that no label sits outside
its diagram, and that no text overlaps. For the narrow view, load the page in a
400-pixel `<iframe>` inside a small host page and screenshot the host. If the machine
has no browser, say in your reply that the page was not rendered.

The pick card has at most three options, each with its trade-off in one line, then your
recommendation with the reason, then what happens if the user picks nothing. Offer only
options you verified can be done.

### 9. Hand off

Stop after the pick card. When the user picks, build the plan with the plan skill the
session provides, and carry over the invariants the audit found (for example: "report
mode never changes a result"), so each build session writes its matrix test — or a
`scripts/property_checker.py` model directly over the real transition functions.

**Exporting approved lifecycles to a domain contract.** When the target repo has a domain
contract (`domain-contract.json` at the repo root, else `.claude/domain-contract.json`;
when both exist, edit only the root file), export each user-approved explicit state machine
into its `lifecycles` section. Create the top-level `lifecycles` object if it is absent.
Write each entry with `states`, `transitions` (mapping each state to its legal next states),
optional `canonical_source`, and `"status": "certified"`, preserving existing lifecycles
and any `"rejected"` tombstones. Run both `python3 "$HOME/.claude/scripts/ontology_cli.py" validate`
and `python3 "$HOME/.claude/scripts/ontology_cli.py" certify` from the repo root and fix any failure
before closing the handoff.

## Gotchas

Each one happened on a real run.

- **2026-11-10, a search that returned nothing was a broken search.** `git grep -E` with
  `\w` found zero enum classes in a repo that had 42. Run each ad-hoc search against a
  known positive before you trust an empty result.
- **2026-11-10, a wrong fault claim.** "The status tool reads the wrong store" came from
  reading one of two functions with the same name. The registered one lived outside the
  package directory. See step 4.
- **2026-11-10, a word map from the code missed half the words.** Production returned 11
  status words and 6 were not in the map. A rule that failed on an unknown word would
  have raised an alert for each.
- **2026-11-10, comment numbers were history.** "2,969 piled up" was true once. A retry
  had cleared it, and one record was left.
- **2026-11-10, a rename splits a client from its server.** A word merge reached 13
  polling scripts. The scripts would change at once and the server only at its next
  deploy, so the poll would wait for a word that never came.
- **2026-11-10, a page nobody rendered.** A test run of this skill skipped the render. Its
  first diagram had a stray label and two arrows that stopped short of their states.
- **2026-11-10, a false overflow.** A headless browser has a minimum window width, so a
  420-pixel screenshot looked clipped. Measure inside a 400-pixel frame.
- **2026-12-06, missing lower bounds on numeric guards.** Running `scripts/property_checker.py`
  with its `values:` check (forcing zero, negative, fraction, and out-of-range inputs) caught
  real HEAD gaps on both `land_phase2.streak_ok` (future timestamps gave negative age `<= 24h`)
  and `borg-trader`'s `evaluate_sleeve_exposure_cap` (negative deployed dollars returned `Ok`),
  and reproduced the `two-phase-land` s04 SIGKILL window in 49 ms without Java.

## References

- `references/signals.md`: the eight sweep sections, what each lead means, what to read next.
- `references/impact-measures.md`: how to measure each impact row, and the rules for a
  production read.
- `references/property-checking.md`: explicit-state property checking over real Python functions.
- `assets/page-template.html`: the page skeleton, with the diagram grammar.
- `scripts/sweep.py`: the sweep (`--help`, `--self-test`).
- `scripts/property_checker.py`: zero-dependency explicit-state checker (`--self-test`).
