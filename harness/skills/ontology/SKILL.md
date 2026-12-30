---
name: ontology
description: Inspect, install, initialize, merge, validate, certify, or drift-scan a repository's domain contract (`domain-contract.json` or its per-checkout starter cache). Use when the user types `/ontology`, asks to "install ontology", "onboard repo ontology", "init ontology", "create/update/sync domain contract", "certify the ontology", "check ontology status", "scan domain contract drift", or "opt out of ontology bootstrap". Works identically across Claude Code, Antigravity, Codex, and GLM. Not for whole-repo health dashboards (`/repo-health`), authoring product specs (`/spec-builder`), or hardening plans (`/plan-harden`).
---

# Ontology — Repository Domain Contract Lifecycle

Manage any git repository's isolated domain contract across all 3 lookup tiers:
1. `<repo>/domain-contract.json` (`repo_root` — wins)
2. `<repo>/.claude/domain-contract.json` (`repo_claude`)
3. `~/.cache/ontology-contracts/<checkout-hash>.json` (`cache` — starter draft, advisory only)

Full schema, field definitions, and scenario rules live in `~/.claude/docs/domain-contract-schema.md` (single source of truth). Run `--help` on `~/.claude/scripts/ontology_discover.py` or `~/.claude/scripts/ontology_cli.py` for full flag lists.

## Invocation forms

Pick the mode from the user's request (default: `status`):

- `/ontology` or `/ontology status` — Show which tier is active, entity/enum/guard counts, and validation status.
- `/ontology install` — One-shot guided onboarding: discover/sync, probe safe `runtime_guard` candidates, ask one decision card, certify with starter scenarios, probe approved guards live, and check git tracking.
- `/ontology init` — Seed an in-repo draft contract (`$CONTRACT`) from code, SQL, ADRs, and specs.
- `/ontology sync` — Refresh `$CONTRACT` via locked `--merge --output`, preserving `certified` and `rejected` records.
- `/ontology validate` — Run schema validation on the active contract.
- `/ontology certify` — Guide promotion of approved `draft` records to `certified` with scenarios, then publish via staged validation + CAS.
- `/ontology scan` — Scan repository code and SQL for canonical drift against `$CONTRACT`.
- `/ontology opt-out` — Add the active checkout path to `~/.gearbox-state/ontology-bootstrap-off.txt`.

## Resolve `$REPO` and `$CONTRACT` first

NEVER hardcode `$REPO/domain-contract.json` without checking `$REPO/.claude/domain-contract.json` first, and NEVER follow symlinks escaping `$REPO`.

First run `git rev-parse --path-format=absolute --show-toplevel` as its own call, and paste the result below: the
command guard refuses every command with a `$` + `(` substitution.

```bash
REPO="<repo root>"
if [ -f "$REPO/domain-contract.json" ] && [ ! -L "$REPO/domain-contract.json" ]; then
  CONTRACT="$REPO/domain-contract.json"
elif [ -f "$REPO/.claude/domain-contract.json" ] && [ ! -L "$REPO/.claude/domain-contract.json" ]; then
  CONTRACT="$REPO/.claude/domain-contract.json"
else
  CONTRACT="$REPO/domain-contract.json"
fi
```

## Modes

### 1. `status` (read-only)

Run the shared locator to inspect whichever tier is active (including the per-checkout starter cache):

```bash
python3 -c '
import pathlib, sys
sys.path.insert(0, str(pathlib.Path.home() / ".claude"))
from lib.ontology.locator import locate_contract, cache_contract_path
loc = locate_contract(pathlib.Path.cwd(), allow_cache=True)
print("active:", loc.source if loc else "none", loc.path if loc else "-")
print("cache_path:", cache_contract_path(pathlib.Path.cwd()))
'
```

If an active contract exists, validate it read-only:

```bash
python3 "$HOME/.claude/scripts/ontology_cli.py" validate --contract "<path>" --json
```

Report the active tier (`repo_root`, `repo_claude`, `cache`, or `none`), counts (`entities`, `enums`, `data_notes`, `runtime_guards`, how many are `certified`), and any validation errors.

### 2. `init` (seed in-repo draft)

If `$CONTRACT` already exists, do NOT overwrite it — switch to `sync` (unless the user explicitly asked to overwrite with `--force`).

```bash
python3 "$HOME/.claude/scripts/ontology_discover.py" --repo "$REPO" --output "$CONTRACT"
python3 "$HOME/.claude/scripts/ontology_cli.py" validate --contract "$CONTRACT"
```

Summarize discovered draft counts and note that `draft` records never block edits until certified.

### 2b. `install` (one-shot guided onboarding)

Use when onboarding a repository onto an active, certified, tracked `domain-contract.json` in one guided pass (instead of chaining `init` -> `certify` -> guard probes -> `.gitignore` by hand):

1. **Discover or sync:** run `init` if `$CONTRACT` is missing, or `sync` if it already exists. If discovery returns no records (no SQL, ADRs or frontmatter folders), do NOT stop: hand-author draft records from the repo's own constants and JSON registries (status tuples, id lists, registry files), and validate every real record against each entity before certifying. Point an enum's `canonical_source` at a line that holds exactly that enum's literals (the scan compares that line's string literals, so a list split across lines or built with an f-string drifts). JSON `runtime_guards` accept only an object root, so a JSON list file cannot be guarded; record that in `data_notes`.
2. **Audit discovered records & probe safe `runtime_guard` candidates (read-only):**
   - Run `python3 "$HOME/.claude/scripts/ontology_cli.py" scan --repo "$REPO" --contract "$CONTRACT" --json` with its stdout sent to a temp file, then report finding counts by `code` before proposing certification. NEVER print the raw scan output: a draft contract can produce tens of thousands of findings (2026-12-08: 31,410 findings, 13.8 MB, cut in the reply).
   - Check uniform frontmatter/JSON folders (e.g., template or manifest directories) against `lib.ontology.frontmatter.parse_frontmatter` + `lib.ontology.policy.validate_record` and only propose a `runtime_guard` candidate where **100% of existing files** parse and validate cleanly (0 parse errors).
   - Check `git check-ignore -v "$CONTRACT"` so you know whether `.gitignore` hides the contract from worktrees.
3. **Ask ONE decision card (human gate):** present discovered counts (live vs any non-live noise to tombstone as `rejected`), any 100%-passing `runtime_guard` candidates, and whether `$CONTRACT` is ignored by `.gitignore`. NEVER auto-activate unapproved `runtime_guards`.
4. **Stage, add starter scenarios, and run all 3 gates:** promote approved records to `status: "certified"` (tombstoning rejected ones), add at least one positive + one counterexample `record` scenario in `$CANDIDATE`, and publish with `python3 "$HOME/.claude/scripts/ontology_cli.py" publish --repo "$REPO" --contract "$CANDIDATE" --target "$CONTRACT" --json`. It writes `$CONTRACT` only when all four gates pass: `validate`, `certify` (`certified == true` and `scenarios.passed_count > 0`), `scan` with 0 findings, and a planted-drift probe (one false value in each certified enum must be flagged). Report its `gates`, `scan_findings_by_code` and `probe_missed`; a missed probe means the scan cannot see drift in that enum, so fix its `canonical_source` before you publish.
5. **Prove any new `runtime_guard` in-process:** NEVER name `~/.claude/hooks` in a shell command (the your-vault egress guard refuses every such call, even a read). Run `python3 -c` with `sys.path` set to `~/.claude`, import `match_runtime_guards` and `validate_guarded_text` from `lib.ontology` (the functions the hook calls), and check one valid text returns `[]` and one invalid text returns findings, in memory, never leaving broken content on disk.
6. **Track in git (if approved):** if `git check-ignore` reported `$CONTRACT` as ignored (e.g., default-deny `/*` `.gitignore`), add `!/domain-contract.json` (or `!/.claude/domain-contract.json`) and commit/PR so worktrees and clones inherit the certified contract.

### 3. `sync` (locked merge into existing contract)

ALWAYS pair `--merge` with `--output` for in-place updates (`--merge` alone prints a read-only preview to stdout).

```bash
REPORT="<scratch folder>/ontology-report.json"
python3 "$HOME/.claude/scripts/ontology_discover.py" --repo "$REPO" --merge "$CONTRACT" --output "$CONTRACT" --report "$REPORT"
python3 "$HOME/.claude/scripts/ontology_cli.py" validate --contract "$CONTRACT"
```

Inspect `$REPORT` (`discovered_counts`, `source_changes`, `unmapped_sources`, `skipped_rejected`, `unresolved_dependencies`) and surface any drift against existing `certified` records. Remove `$REPORT` when done.

### 4. `certify` (promote drafts safely)

Checklist (follow in order):
- [ ] Run `sync` first so `$CONTRACT` reflects current code and specs.
- [ ] Review candidate `draft` entities, enums, lifecycles, policies, and guard candidates with the user. NEVER place unapproved candidate guards in executable `runtime_guards` (keep them in `data_notes`).
- [ ] Stage promoted changes (with positive + counterexample `scenarios`) into a temp file `$CANDIDATE`, recording the pre-edit SHA-256 of `$CONTRACT`.
- [ ] Publish with one command. It runs validate, certify, scan and a planted-drift probe on `$CANDIDATE`, then CAS-writes `$CONTRACT` through `write_contract_locked` only when all four pass:
  ```bash
  python3 "$HOME/.claude/scripts/ontology_cli.py" publish --repo "$REPO" --contract "$CANDIDATE" --target "$CONTRACT" --json
  ```
- [ ] If `published` is false, `$CONTRACT` is unchanged: surface the failed `gates` entry. NEVER write `$CONTRACT` by hand to get past a failed gate.

### 5. `scan` and `validate` (read-only)

```bash
python3 "$HOME/.claude/scripts/ontology_cli.py" validate --contract "$CONTRACT"
python3 "$HOME/.claude/scripts/ontology_cli.py" scan --repo "$REPO" --contract "$CONTRACT"
```

### 6. `opt-out`

Append `$REPO` (one canonical path per line) to `~/.gearbox-state/ontology-bootstrap-off.txt` so background `SessionStart` bootstrap skips this repository.

## Gotchas (from live runs)

- **Premature guard activation:** Writing `status: "certified"` directly to `$CONTRACT` before `certify` and `scan` pass immediately activates `domain-contract-guard.py` on an unverified guard. Always validate, certify, and scan `$CANDIDATE` first, then publish with `write_contract_locked`.
- **Shadowing `.claude/domain-contract.json`:** Running `ontology_discover.py --output "$REPO/domain-contract.json"` in a repo that already stores its contract at `.claude/domain-contract.json` creates a second file that silently shadows the original. Always run the two-path `$CONTRACT` check above.
- **Read-only `--merge` preview:** Passing `--merge` without `--output` prints merged JSON to stdout and leaves `$CONTRACT` untouched. Always pair `--merge "$CONTRACT"` with `--output "$CONTRACT"` to persist.
- **Default-deny `.gitignore` hides `$CONTRACT` from worktrees:** Repos with `/*` in `.gitignore` leave `domain-contract.json` untracked and invisible to `.plan-worktrees/*` and fresh clones. Always run `git check-ignore -v "$CONTRACT"` during `/ontology install` and offer to allowlist + commit it.
