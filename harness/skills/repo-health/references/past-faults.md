# Past faults: how many old bugs would a check have refused?

Use this before you add CI checks to a repo, and again after each round of new checks. It answers one
question with a number: of the bugs that this repo already repaired, how many would the check have
refused before the merge? A guess is not enough. In example-project, readers of 772 old bugs named a machine
rule for 37% of them; every public lint rule together caught under 1%.

`S=<skill>/scripts/past_faults.py`, and one folder per repo, for example `D=~/.gearbox-state/past-faults/<repo>`.
The folder holds copies of the repo's code: keep it on this machine and out of git.

1. **List and hide.** `python3 $S list --repo <repo> --dir $D`. It lists every commit whose title starts
   with fix, hotfix, bug or revert and that changes code. It hides the newest quarter (`hidden.json`).
   The border never moves. Whoever writes checks must not read a repair after the printed date.
2. **Read the older repairs** (agents, in shards). One JSON line per repair in `$D/rows/older-<n>.ndjson`:
   `sha`, `bug` (true only for wrong behaviour), `fault` (one sentence), and the cheapest check that
   would refuse it. Scan the shards for secrets with `gitleaks dir` before an agent reads them.
3. **Copy the files.** `python3 $S corpus --repo <repo> --dir $D` writes each repair's files before and
   after it. For a check that compares files, add the unchanged one: `--with docker-compose.yml`.
4. **Score a check.** `python3 $S score --dir $D --check '<command> {root}' --today <repo> --pack $D/pack.ndjson`.
   The command prints `path:line: RULE text`. A check that must see one version of the repo at a time
   needs `--each` (slower: one run per version). `--today` counts what the check reports in today's code.
   The copy holds only the files that a repair changed. A check that asks if a path exists, or compares two
   files, needs `corpus --tree-list` (writes `.tree`: mode and path of every file) and `--with <path>`.
   Without them its result is "not measured", never 0.
5. **Judge each reaction.** A rule can react by chance to a repair of something else (33 of 71 in the first
   example-project round). Compare `report` with `fault` in the pack and write `{"sha", "rule", "same"}` to
   `$D/judged-older.ndjson`; keep `report` in the row, so a changed rule needs a new verdict. The judge is
   not the writer of the rule. Only `same: true` counts as caught.
6. **Improve in rounds** until two rounds add nothing. For each rule, compare what it caught with what it
   reports today: repair the true reports, and drop or narrow a rule that is mostly wrong.
7. **Take the honest score once, at the end.** An agent that wrote no check reads the hidden quarter
   (step 2 with `hidden-<n>.ndjson`), then `corpus --part hidden` and `score --part hidden`. The output
   gives totals only. After somebody reads it to improve a check, it is no longer hidden.

Put each kept check where the repo already runs its checks (a lint rule, a type setting, a unit test that
scans the code), with today's accepted reports in a baseline that can only shrink. `$D/scores.ndjson`
keeps every score, so a later run shows a fall.
