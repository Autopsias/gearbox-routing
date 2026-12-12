# /improve step 4a: Enforcement Gap Detection

Moved verbatim from `skills/improve/SKILL.md` (Phase 4). Read it when Phase 4 runs.

For each existing rule in config files, check if the current conversation shows it being violated.

**One order for every finding, new or repeated, whose mistake has a shape** (a command, a
path, a file, a setting). A new gap with no rule yet follows it too; a rule that was
violated is only the common case. Offer the first that is possible and say in the finding
why each earlier one is not:

1. **Remove the cause** (ledger `layer: shape`). Can the thing that makes the mistake
   possible be removed or restructured: a stale file, an unpinned default, a shell option?
   Propose the exact change (the file to delete, the default to pin, the option to drop).
2. **Add a row to `hooks/command_rules.json`** (ledger `layer: check`). When the mistake is a
   command or path a pattern can match, propose one row: `pattern`, `fix` (the text the
   agent reads when refused), `gap` (the ledger key) and `date`, plus a plant-and-allow test
   line: one command that must be refused and one near miss that must pass. Read the rows
   already in the table first; extend a row before you add a near-duplicate.
3. **Text** (ledger `layer: text`). A rule in CLAUDE.md, a skill or a memory note. Only when
   steps 1 and 2 are impossible. Rules of judgement (how to write, when to ask) have no
   shape and go straight here.

The recommended option is the first one that is possible. Do not also propose a later one
for the same finding, except that a text rule may keep the reason for a row or removal.

**A finding for a check or a rule lists the old occurrences.** Run `git grep -n` for the old
pattern in named folders (never `grep -r` at a repo root) and list each hit. The same change
removes them, or the finding says why one stays. A row that refuses a pattern the repo itself
still uses fails on its own files.

For step 3 only, when the rule was violated once suggest strengthening (emphasis, position,
examples); when it shows a pattern of repeated violation (across sessions in full scope, OR
multiple times within the current conversation in current-only scope) say so in the finding:
repeated violation of a text rule is the sign that steps 1 and 2 were not looked at hard
enough. A settings-file hook (`PreToolUse`, `PostToolUse`) is a last resort for shapes the
table cannot match (for example a tool other than Bash); generate its complete JSON config
and ask the scope question below.

When presenting enforcement gap findings in Phase 5, offer these options, in this order:
- "Remove the cause" - the exact change. Presented alone when removal is possible; the other options do not apply to that finding.
- "Add a command-rules row" - include the row JSON and the plant-and-allow line in the finding.
  A new row starts with `"mode": "observe"`: it logs each command it would have refused to
  `~/.gearbox-state/command-rules-hits.ndjson` and blocks nothing. For each observe row, read the raw NDJSON
  (the `rule` key is the row's `gap`; the cap drops the oldest half silently, so a missing old hit is
  not proof of none) and list its hits beside the row's `date`; propose `enforce` when every hit was a real fault, removal when any hit was
  false. Zero hits since the `date` is never a reason to promote: keep observing, check the
  keyword is in the settings.json fast path, or remove the row. Observe mode does not make a slow pattern safe: the hook runs every pattern on every
  keyword command with a 15 s timeout and `onFailure: block`. A new row also needs its keyword
  added to the `grep -qF` fast path in the `command-rules` entry of `settings.json`, or it never
  runs and its observe log reads zero.
- "Write the rule" - text, with NEVER/ALWAYS emphasis at the top of its file.
- "Strengthen rule" - for an existing text rule violated once.
- "Settings hook" - only for a shape the table cannot match. Follow up with a second AskUserQuestion: "Which scope should this hook be configured at?" with options: "Project (.claude/settings.json)", "Global (~/.claude/settings.json)", "Project local (.claude/settings.local.json)"
