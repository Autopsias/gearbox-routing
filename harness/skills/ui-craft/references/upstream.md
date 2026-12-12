# Taking a new upstream release

ui-craft vendors two upstream folders, each pinned in `vendor.json` by name:

| name | repo | path | folder | used for |
|---|---|---|---|---|
| `stageshow` | benjitaylor/skills | stageshow | `vendor/stageshow` | design rules, checklist, reviewer brief, box-fit checker |
| `jury` | juliobsz/skills | jury/scripts | `vendor/jury` | capture scripts: `shoot.mjs` (frames + `report.json`), `serve.mjs`, `audit.mjs`, `browser.mjs` |

The vendored copy is prompt text and code that agents follow and run, so a new release is
read before it is pinned. Nothing applies an update by itself. The weekly drift job
(`scripts/gearbox-weekly-drift.sh`, Mondays 09:00) sends "ui-craft: upstream update to review"
when upstream content changes; `vendor.py` below says the same on demand.

Run every step from `~/your-private-harness` (the source repo), never in `~/.claude`.
`VP` is `python3 skills/repo-health/scripts/vendor.py --skill-dir skills/ui-craft`.
Set `NAME` (`stageshow` or `jury`), then `REPO` and `SUBPATH` from its `vendor.json` entry.

```
- [ ] 1. Confirm: $VP check  → UPDATE $NAME
- [ ] 2. List the commits: $VP diff $NAME
- [ ] 3. Read the real diff of every changed file
- [ ] 4. Replace the whole tree from the new commit; hash must match upstream
- [ ] 5. Move pin, tree and reviewed in vendor.json
- [ ] 6. check_refs.py, then the entry's own checks (below)
- [ ] 7. Smoke test: one REVIEW on a known page
- [ ] 8. One commit: tree + vendor.json (+ real-pages.md if step 6 changed it)
```

3. **Read the diff, not the commit list.**
   `gh api repos/$REPO/compare/<pin>...<new> --jq '.files[] | select(.filename|startswith("$SUBPATH/")) | .filename + " " + .status'`,
   then read the patch of each file that matters (`.patch` of that entry). Three questions for
   both entries: did a script gain network access, file writes outside its `--report`/`--out`,
   or `eval`; did `package.json` add a dependency (vet it: maintained in the last weeks, widely
   downloaded); did `SKILL.md` or a reference change what an agent will do. Any "yes" is a
   finding to put to the owner before you go on. For `jury` three more:
   - did the axe-core CDN host (`cdn.jsdelivr.net`) or its `sha384` in `shoot.mjs` change;
   - did `serve.mjs` change its bind address (it must stay `127.0.0.1`);
   - did any `report.json` field that ui-craft reads change name or meaning
     (`test_vendor_pins.py::test_report_fields_named_in_skill_exist_in_pinned_shoot` lists them;
     run it after the swap).
4. **Replace the whole subtree.** Download the tarball of the new commit into a new empty
   scratch folder, then `git rm -r -q skills/ui-craft/vendor/$NAME` and copy the new
   `$SUBPATH/` contents in its place (never `rm -rf` in the same command; for `jury` the folder
   holds exactly the files of `jury/scripts`, no README or LICENSE added, because `vendor.py`
   hashes every file under `vendor/<name>`). Upstream's tree hash is the `git rev-parse
   <new>:$SUBPATH` of a shallow fetch, or the `sha` of the entry in
   `gh api "repos/$REPO/contents/<parent>?ref=<new>"`; `$VP verify` must then print `ok` for
   every entry. Never edit a file inside the tree to make it fit.
5. Update `pin`, `tree` and `reviewed`; update `audit` or `caveat` if step 3 changed them.
   The next `scripts/stage.sh` builds a fresh Stageshow work copy, because its folder name
   carries the tree hash. Old work copies under `~/.cache/ui-craft/` can go. A public copy
   without `vendor/` rebuilds one entry with `scripts/fetch_vendor.sh <name>`, which refuses a
   tree whose hash is not the pinned one.
6. `python3 skills/ui-craft/scripts/check_refs.py` must exit 0.
   - `stageshow`: read the diff of `references/craft.md`, `verify.md` and `review.md` once more
     against `references/real-pages.md`: a new rule may need a real-page reading, and a dropped
     rule may leave a reading with nothing to adapt.
   - `jury`: `~/.claude/scripts/pytest-m -q skills/ui-craft/scripts/test_vendor_pins.py`.
7. Run REVIEW steps 1 to 3 on one page you reviewed before and compare the frames and the
   `layout.mjs` lines (and, for `jury`, the `report.json` keys) with the last run. Axe runs in the
   reduced-motion desktop context only: REVIEW calls contrast measured for that view alone.
