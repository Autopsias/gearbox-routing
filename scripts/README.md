# scripts/

These scripts test the repo, update installed routing profiles and export `harness/`. Run
them from the repo root.

| Script | What it does | Command |
|---|---|---|
| `check.sh` | Runs the tests and checks, as CI does | `bash scripts/check.sh` |
| `update.py` | Previews or applies routing updates to your installations | `python3 scripts/update.py` |
| `build_catalog.py` | Writes `docs/CATALOG.md`; `--check` only reports if it is old | `python3 scripts/build_catalog.py` |
| `check_inventory.py` | Fails on broken links, unused test fixtures and oversize skills | `python3 scripts/check_inventory.py` |
| `sync-from-claude.py` | Exports the private source into `harness/` and scans the repo (maintainers) | [Run an export](../docs/HARNESS.md#run-an-export) |
| `sync_scrub.py` | Rewrite rules for the export; not run directly | imported by `sync-from-claude.py` |
| `sync_scan.py` | Scan layers for the export and the pre-push hook; not run directly | imported by `sync-from-claude.py` |
| `sync-from-claude.manifest.example.json` | Fake manifest that shows the schema | copy it outside the repo |
| `test_*.py` | Tests for the scripts, installers and docs | `pytest scripts -q` |

## `update.py`

The command above is a preview. To update, run:

```bash
python3 scripts/update.py --apply --i-understand-this-mutates-live-home
```

It needs a clean `master` checkout and fetches first. `--offline` uses your copy as it is.
See [the installation guide](../docs/INSTALL.md) for its limits.

## `sync-from-claude.py` options

The export never commits and never pushes. The real manifest must be outside this repo
([why](../GENERICIZATION.md#why-the-manifest-lives-outside-this-repo)).

| Option | Effect |
|---|---|
| `--manifest PATH` | Required. Your private manifest. |
| `--source DIR` | Required for an export. The private source clone. |
| `--private-commit SHA` | The pushed source commit. Without it, the local HEAD is recorded and marked as not pushed. |
| `--scan-only` | Scans the current repo and copies nothing. |
| `--allow-missing-scanner` | For local work only. With no scanner, the result is `INCOMPLETE`, not publishable. |
| `--scan-report-out PATH` | Writes the report as text. |
| `--scan-status-out PATH` | Writes the status as JSON: `green`, `red` or `incomplete`, with hit counts. |

Exit codes: 0 is green or `INCOMPLETE`, 1 is a scan finding, 2 is a setup or tool failure.
See [how the scans decide](../GENERICIZATION.md#how-the-scans-decide).

## Provenance: split by tier

To find which source revision produced an export, read `exported_at` in
`harness/SYNCED-FROM` at that commit. Then search your ledger for the same value.

- **Public:** `harness/SYNCED-FROM` holds `exported_at` and `pipeline_version` only
  ([why](../GENERICIZATION.md#provenance-what-the-export-stamps-and-what-it-does-not)).
- **Private:** `gearbox-export-provenance.jsonl`, next to your manifest. One JSON line for
  each export: the source revision, whether it was the pushed SHA, whether the source had
  uncommitted changes, and both folders.

This ledger is the only record of the revision. If the script cannot write it, the export
fails with exit 2. A row is added only after each scan is green. A failed or skipped run
marks the stamp `unrecorded_export`, so scans and pushes stay red until a full export passes.
