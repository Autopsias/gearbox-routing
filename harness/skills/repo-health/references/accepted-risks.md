# Accepted risks

`sec.dep-vulns` and `sec.supply-chain` read an optional
`.claude/health/accepted-risks.json` in the target repo: a JSON list of objects
with exactly the keys `id, package, kind (advisory|maintenance), reason, ruling,
accepted_on, review_by, expires, fix_available, accept_despite_fix`. After the
tool runs, ask which findings are still open:

`python3 <skill>/scripts/health.py accepted --repo <repo> advisory:<id> maintenance:<package> …`

A `kind=advisory` row matches an advisory id; `kind=maintenance` matches a package
the supply-chain probe warns on. An unexpired match is reported as
`accepted (<ruling>)` and does not fail the row: when `all_accepted` is true, record
`pass` with the printed `detail`. An expired row is ignored and named. A row with
`fix_available=true` counts only when `accept_despite_fix=true`. A malformed file
or row is named in `detail`, never read as "nothing accepted".


## Scanner results that were read

`sec.sast` reads the same file. A raw Semgrep result is a question, not a fault. When
somebody read one in its context and found no fault, add a `kind=sast` row. `id` is the
`key` of the finding in `repo-health-sast-open.json` (in the common git dir, with the
rule, path and line); `package` can be empty; `reason` says what makes the code safe.
Take `expires` 90 days ahead or less, because the row cannot see a change in a caller.

- The key holds the rule, the path, the matched text and the outermost function around it
  (outside a Python function: 10 lines on each side; a change further away is not seen). A move keeps the answer. A change of that text ends it:
  the result counts again, so read it again.
- One row covers one finding. Two equal lines in one file need two rows with the same `id`.
- A result with no valid row counts: high severity is `fail`, lower is `warn`.
- NEVER write a row for a confirmed fault, or for a result that you did not read. Repair a
  confirmed fault; it stays `fail` until then.
- After you add rows, run `scan-sast` again. Findings of a scan before 2026-12-29 have no
  key; run one `scan-sast --full` first.

## Large files

`hyg.large-files` reads the same file. A `kind=large-file` row has the keys above
plus one more, `max_bytes` (a whole number above 0). `id` is the exact
repo-relative path (no patterns); `package` can be empty. An unexpired row accepts
the file up to `max_bytes`, and the check names it. A larger file warns, and an
expired row accepts nothing. Two rows for one path accept nothing, even when
one is broken, so keep one row per file. The `fix_available` rule above applies too.

A file that grows, such as a log, needs room above its present size.
`evals/routing/outcomes.ndjson` was 5.7 MB:

```json
[{"id": "evals/routing/outcomes.ndjson", "package": "", "kind": "large-file",
  "reason": "growing routing log, kept in git", "ruling": "<the owner's words>",
  "accepted_on": "2026-12-26", "review_by": "2027-12-26", "expires": "2027-12-26",
  "fix_available": false, "accept_despite_fix": false, "max_bytes": 20000000}]
```
