# Plain decisions: how to ask the owner to approve changes

Read this right before you print proposed changes or a decision card. `/improve` and
`/worth-adopting` both use it.

**Why:** until 2026-12-23 each `/improve` item carried its file, its exact edit, a log quote
and a test result in the chat, about 230 words per item. A "write plainly" rule already
existed and did not help, because the same format demanded the technical parts. The owner
approved almost every item and then said that he could not tell what he was deciding on.
The technical detail is for the agent that builds the change, so it goes to a file.

## Two places

- **The chat** holds only what the owner needs to decide.
- **The details file** holds the rest: file names, exact edits, quotes, test results, scores,
  tags and run records. The calling skill names the file. Link it once, at the end.

## The chat reply, in this order

1. **Conclusion.** Two sentences at most: what we learned, and what I suggest we do about it.
   A reader who stops here knows the point.
2. **The changes**, as numbered items in the shape below, most useful first.
3. **One line for the rest:** what needs no decision, and the link to the details file. Add a
   line only for something that weakens the conclusion ("I could not read last week's sessions").
4. **The question.**

### One item

```
**1. <What will be different for you, written as a result>**
- **Today:** <what goes wrong now, told as something that happened to you, and what it cost>
- **If you say yes:** <what you will notice afterwards, and what it costs you: time, money, risk, or "no cost to you">
- **If you say no:** <what keeps happening>
```

- 70 words per item at most, and 20 words per sentence at most.
- One idea per item. Two changes that can be accepted separately are two items.
- When the change deletes something or blocks an action, say whether it can be undone.
- When you are not sure of the cause or the gain, say so in "Today" or "If you say yes".
- When the owner refused it before, say when, and what is new since then.

### Words that stay out of an item and out of the question

- File, function, setting and option names, code, log text, and commit or session numbers.
- The words of the skill itself: finding, gate, batch, tier, confidence, replay, sighting, ADOPT,
  TRIAL, PARK, DROP, smallest form, carry cost, drop challenge.
- A tool that the owner does not start by hand. Say what it does: "the program that installs
  your setup", not its name. Names of products he uses (Orca, your-vault, Outlook) are fine.

Exception: when the owner must type or open something, give that exact text.

### The question

The app can show the question without the list, so the question must make sense alone. Name each
change in one short plain sentence with its number. Each option says what happens next: what
I do, what the owner does, and how long it takes. Say what happens if he does nothing.

ALWAYS run `find ~/.gearbox-state/dispatch/coordinator-alive -mmin -30` before you ask, because a hook
refuses the question box while the owner answers on the Today page (20 of 20 boxes from
2026-12-28 to 2026-12-30, each written twice). When the command prints the file, write the
question as text and end the turn:

```
**Decision A: <the question>?** <1 or 2 sentences of context>
- **A1 (my pick):** <option, and why>
- **A2:** <option, and its trade-off>
If you do nothing: <what then happens>

Needs you: decision A (my pick: A1).
```

Use one letter per question. When it prints nothing, use AskUserQuestion.

## Check before you send

Read each item as someone who saw none of the work. Answer from its text alone:

1. What goes wrong today?
2. What will I see that is different?
3. What does yes cost me, and what does no cost me?

If an answer needs a file name, a tool name or an earlier message, rewrite the item.

Then count the words of each item, headline included, with a command (`wc -w`). Over 70, take a fact
out and count again. Why: in the first test nobody counted, and all five items had
79 to 94 words.

## Example (a real item from 2026-12-23)

Before:

> **A deploy that updates its own script should finish with the new version** `[batch]`
> Problem: `gearbox deploy` can replace its own script halfway, but then it finishes with the old
> text. If you say yes: File: `scripts/gearbox`, after the sync step. Proposed: `if` this file is
> the deployed script and the sync changed it, `then` release the lock and `exec bash …`.
> Evidence: `[Improvement | Medium | this session]` "WARNING: a new session did not show the …"

After:

> **1. Installing a change to your setup works the first time**
> - **Today:** when an update changes the installer itself, the installer finishes with its old
>   version. Today it showed a warning that was already fixed, and I had to install twice.
> - **If you say yes:** the installer restarts itself once on the new version. Those installs take
>   about one minute longer.
> - **If you say no:** each change to the installer needs a second install by hand.
