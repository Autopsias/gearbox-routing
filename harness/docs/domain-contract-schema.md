# Gearbox Domain Contract Schema (`domain-contract.json` v1)

`domain-contract.json` is a zero-dependency JSON contract that records a repository's domain ontology, validation rules, operational caveats, and certification tests. Every top-level section is optional so a repository can adopt the contract incrementally.

The contract lives at `<repo>/domain-contract.json` (fallback: `<repo>/.claude/domain-contract.json`; when both exist, the root file wins and validation warns).

## The Six Questions

Each section of `domain-contract.json` answers one of six questions:

| Question | Contract Sections |
|---|---|
| 1. What concepts exist? | `entities` (with `inherits` and `synonyms`), `lifecycles` |
| 2. How do they map to stored values? | `enums`, `forbidden_bare_words`, `entities[].sql_table`, `entities[].row_filter`, `entities[].identity_field` / `identity_fields` |
| 3. How do they relate? | `relations` |
| 4. What is measured and what caveats apply? | `measures`, `data_notes` |
| 5. What rules apply? | `policies`, `runtime_guards` |
| 6. How is a rule proven? | `scenarios`, `invariants` |

---

## Common Record Fields & Integrity Rules

### Review Status (`status`) and `canonical_source`

Every record in the ten reviewable sections — `enums`, `forbidden_bare_words`, `entities`, `relations`, `measures`, `data_notes`, `lifecycles`, `policies`, `invariants`, and `runtime_guards` — carries:

- `status` (required): `"draft" | "certified" | "rejected"`.
  - `draft`: newly discovered or under review.
  - `certified`: human-reviewed and locked against automatic overwrite by discovery.
  - `rejected`: a tombstone for a draft that a human removed, kept so re-running discovery never re-adds it.
- `canonical_source` (optional): `"<relpath>:<line>"` (or `"<relpath>"`) pointing to the authoritative source file in the repository.

A policy's operational `lifecycle` (`active | retired | superseded`) is a separate field from its review `status`.

### Cross-Status Reference Rules

- Non-`rejected` records (`entity.inherits`, `relation.source`, `relation.target`, `data_notes` with `scope` `"entity"` or `"field"`, and `runtime_guards[].entity`) may **never** reference a `status: "rejected"` tombstone.
- `status: "certified"` records may **never** inherit from or target a `status: "draft"` entity.
- `status: "draft"` records may inherit from or target `draft` or `certified` entities.
- `status: "rejected"` tombstones are exempt from outgoing target checks.

### Embedded NUL Rejection

All string fields in `data_notes` and catalog-exported metadata on `entities`, `relations`, and `measures` reject embedded NUL bytes (`\u0000`). Validation reports the offending record and field name.

---

## Top-Level Sections

### `meta`

Repository metadata (optional).

```json example
{
  "meta": {
    "schema_version": 1,
    "repo": "my-repo",
    "glossary_path": "CONTEXT.md"
  }
}
```

- `schema_version` (required when `meta` is present): must be integer `1`.
- `repo` (optional string): canonical repository name.
- `glossary_path` (optional string): repo-relative path to the human glossary.

### `enums`

Mapping of `<enum_name>` to canonical value lists.

```json example
{
  "enums": {
    "classifications": {
      "values": ["Public", "Internal", "Confidential", "Restricted", "MNPI"],
      "canonical_source": "src/classification.py:23",
      "forbid_literal_duplication_in": ["src/**/*.py", "tools/**/*.py"],
      "status": "certified"
    }
  }
}
```

- `values` (required): non-empty list of unique non-empty strings.
- `canonical_source` (optional): repo-relative `<path>` or `<path>:<line>`. During static scan, if `canonical_source` is omitted, canonical-drift checking is skipped for that enum; if declared and untracked by Git, the scanner reports an invalid source reference; if tracked and its literal list differs from `values`, the scanner reports canonical drift.
- `forbid_literal_duplication_in` (optional): list of repo-relative globs where duplicating the literal value list is flagged.
- `status` (required): `draft | certified | rejected`.

### `forbidden_bare_words`

List of unqualified terms that must appear in a qualified form within scanned files.

```json example
{
  "forbidden_bare_words": [
    {
      "term": "group",
      "allowed_qualified_forms": ["group_id", "target_group"],
      "scan_globs": ["apps/**/*.py"],
      "canonical_source": "CONTEXT-MAP.md:14",
      "status": "certified"
    }
  ]
}
```

- `term` (required): non-empty bare word string.
- `allowed_qualified_forms` (required): list of strings showing valid qualified replacements.
- `exclude_patterns` (optional): list of regular expression strings; any candidate occurrence whose span on the line is covered by a match of an exclusion pattern (such as rollout milestones `Phase 2`, quoted meta-mentions, or generic metadata headers) is skipped.
- `scan_globs` (optional): list of repo-relative globs to scan (defaults to all tracked files if omitted).
- `canonical_source` (optional), `status` (required).
- Scanner findings emit one finding per occurrence with repo-relative `path`, 1-based `line`, 1-based byte `column`, and matched `term`.
- **External scan cache:** `scan_repo` caches per-file scan results keyed by `(relpath, st_mtime_ns, st_size, contract_sha256)` outside the target repository under `$ONTOLOGY_SCAN_CACHE_DIR` (default `~/.cache/ontology-scan/`), never writing inside the target repo.
- **`--expected` semantics:** `ontology_cli.py scan --repo <repo> --expected <file>` compares against **all** finding codes emitted by `scan` (both `duplicate_enum_literal` / `canonical_drift` and `forbidden_bare_word` when both sections are active). An enum-only expected file therefore flags any active `forbidden_bare_word` findings in `false_positives` and exits non-zero; callers scoring enum duplicates separately filter `findings` by `code == "duplicate_enum_literal"`.

### `entities`

Mapping of `<entity_name>` to class definitions. Entities support single inheritance via `inherits`.

```json example
{
  "entities": {
    "base_note": {
      "description": "Core vault note.",
      "identity_field": "id",
      "row_filter": "deleted_at IS NULL",
      "sql_table": {
        "table": "notes",
        "database": "index.sqlite",
        "column_map": {
          "own_output": null
        }
      },
      "required_fields": {
        "id": {"type": "string", "description": "Stable note ID"},
        "classification": {"type": "string", "enum": "classifications"}
      },
      "optional_fields": {
        "own_output": {"type": "boolean", "description": "Computed MCP flag"}
      },
      "synonyms": ["note"],
      "canonical_source": "src/models.py:10",
      "status": "certified"
    },
    "decision_note": {
      "inherits": "base_note",
      "required_fields": {
        "effective_date": {"type": "date"}
      },
      "status": "certified"
    }
  }
}
```

- `inherits` (optional): parent entity name. Inheritance cycles are rejected. Child `required_fields` and `optional_fields` merge over parent fields (child overrides same-named parent field).
- `description` (optional string), `row_filter` (optional string), `synonyms` (optional list of strings).
- `identity_field` (optional string) **or** `identity_fields` (optional ordered list of `>= 2` distinct strings): mutually exclusive. Every named identity field must exist in the entity's resolved fields (own or inherited).
- `sql_table` (optional): either a non-empty physical table name string, or an object `{ "table": str, "database"?: str, "column_map"?: { "<field>": "<col>" | null } }`.
  - Mapping a field to `null` marks it as unstored/computed and omits it from SQL column catalogs.
  - Validation rejects any `sql_table.column_map` that maps `identity_field` or any member of `identity_fields` to `null`, or that maps two resolved fields to the same physical column name.
- `required_fields` / `optional_fields` (optional mappings of `<field_name>` to field spec):
  - `type`: `"string" | "integer" | "number" | "boolean" | "array" | "object" | "date" | "datetime"`. Type `"number"` rejects non-finite floats (`NaN`, `±Infinity`).
  - `minimum` / `maximum` (optional numbers): inclusive lower/upper bounds for `"integer"` or `"number"` fields (also exported to JSON Schema).
  - `enum` (optional): named enum in `contract.enums` or inline list of allowed strings.
  - `regex` (optional): regular expression pattern for string values.
  - `lifecycle` (optional): named lifecycle in `contract.lifecycles` whose `states` constrain this field.
  - `description` (optional string).
- `canonical_source` (optional), `status` (required).

### `relations`

List of cross-entity relational constraints.

```json example
{
  "relations": [
    {
      "id": "superseded_by",
      "source": "base_note",
      "target": "base_note",
      "source_field": "superseded_by",
      "description": "Points a retired note to its replacement.",
      "direction": "directed",
      "multiplicity": "1:N",
      "acyclic": true,
      "referential_integrity": true,
      "nullable": true,
      "status": "certified"
    }
  ]
}
```

- `id` (required): unique relation identifier.
- `source`, `target` (required): declared entity class names.
- `source_field` (optional): field on source records holding target key(s); defaults to `id`.
- `description` (optional string).
- `direction` (optional): `"directed" | "bidirectional"` (default `"directed"`).
- `multiplicity` (required): `"1:1" | "1:N" | "M:N"`. When `"1:1"`, cross-record validation enforces functional uniqueness (no two source records may reference the same target key).
- `acyclic` (optional bool, default `false`): when `true`, cross-record validation rejects cycles (including self-loops).
- `referential_integrity` (optional bool, default `false`): when `true`, every non-null reference must resolve to a target record (including target subclasses).
- `nullable` (optional bool, default `true`): when `false`, `source_field` must be present and non-null on every source record.
- `canonical_source` (optional), `status` (required).

### `measures`

Optional list of derived metrics.

```json example
{
  "measures": [
    {
      "id": "open_tasks",
      "unit": "count",
      "time_grain": "day",
      "zero_or_null_behavior": "zero_when_empty",
      "expression": "COUNT(*) WHERE status = 'open'",
      "canonical_source": "src/metrics.py:12",
      "status": "certified"
    }
  ]
}
```

- `id`, `unit`, `time_grain`, `zero_or_null_behavior`, `expression` (required strings).
- `canonical_source` (optional), `status` (required).

### `data_notes`

Optional list of operational caveats for agents querying tables, entities, or fields.

```json example
{
  "data_notes": [
    {
      "id": "note-own-output",
      "scope": "field",
      "target": "base_note.own_output",
      "kind": "source_caveat",
      "content": "Computed at read time; never treat as independent evidence.",
      "canonical_source": "src/read.py:59",
      "status": "certified"
    }
  ]
}
```

- `id` (required unique string), `content` (required non-empty string).
- `scope` (required): `"repo" | "entity" | "field"`.
- `target` (required):
  - when `scope` is `"repo"`: `"*"` or the `meta.repo` name.
  - when `scope` is `"entity"`: a declared entity name.
  - when `scope` is `"field"`: `"<entity>.<field>"` naming a declared entity and one of its resolved fields (own or inherited).
- `kind` (required): `"grain_warning" | "unit_rule" | "time_policy" | "source_caveat" | "join_warning" | "business_definition"`.
- `canonical_source` (optional), `status` (required).

### `lifecycles`

Mapping of `<lifecycle_name>` to named state machines.

```json example
{
  "lifecycles": {
    "draft_state": {
      "states": ["open", "approved", "archived"],
      "transitions": {
        "open": ["approved", "archived"],
        "approved": ["archived"],
        "archived": []
      },
      "status": "certified"
    }
  }
}
```

- `states` (required): non-empty list of unique state strings.
- `transitions` (required): mapping from each state to a list of legal next states (every key and target state must appear in `states`).
- `canonical_source` (optional), `status` (required).

### `policies`

List of structured business rules evaluated against action records.

```json example
{
  "policies": [
    {
      "id": "archive-read-no-action",
      "authority": "owner-ruling-2026-09-01",
      "applicability": {
        "kind": "archive",
        "target_entity": "thread",
        "context": {"unread": false, "action_required": false}
      },
      "constrained_fields": ["folder"],
      "permitted_changes": {"folder": ["Archive"]},
      "required_identities": ["assistant"],
      "effect": "allow",
      "effective_date": "2026-09-01",
      "lifecycle": "active",
      "superseded_by": null,
      "status": "certified"
    }
  ]
}
```

- `id` (required unique string), `authority` (required string), `effective_date` (required string).
- `applicability` (required object): matches only `kind`, `target_entity`, and `context` keys of an action record.
- `required_fields` (optional list of strings): keys of `action.fields` that must be present and non-null when the policy evaluates (`DENY` listing missing fields otherwise).
- `constrained_fields` (required list of strings): names keys of `action.fields`.
- `permitted_changes` (required object or list): permitted values or structured matchers for constrained fields:
  - Plain list or scalar: exact equality match (with closest-match suggestions on lists).
  - Structured matcher object:
    - `{"prefix_in": ["prefix1:", ...]}`: string value must start with one of the listed prefixes; refusal returns closest-prefix suggestions (or all prefixes when `<= 20` and none pass cutoff).
    - `{"gt": N, "ge": N, "lt": N, "le": N, "finite": true}`: numeric value (non-boolean) must satisfy every declared bound and, when `finite: true`, `math.isfinite(value)`.
- `required_identities` (required list of strings): actor identities required for the action.
- `effect` (required): `"allow" | "deny" | "escalate"`.
- `lifecycle` (required): `"active" | "retired" | "superseded"`.
- `superseded_by` (optional string or `null`): replacement policy ID when superseded or retired.
- `canonical_source` (optional), `status` (required).
- **Precedence & Contradictions (v1):** v1 has no precedence field. Both the policy evaluator and contradiction checker select the exact same policy set: `lifecycle == "active"` and `status != "rejected"`. Certification rejects any selected pair whose `applicability` overlaps with conflicting `allow` and `deny` effects.

### `scenarios`

List of positive and counterexample certification test cases.

```json example
{
  "scenarios": [
    {
      "id": "scn-archive-ok",
      "kind": "positive",
      "mode": "action",
      "policy_id": "archive-read-no-action",
      "action": {
        "kind": "archive",
        "actor_identities": ["assistant"],
        "target_entity": "thread",
        "target_id": "t-1",
        "fields": {"folder": "Archive"},
        "context": {"unread": false, "action_required": false}
      },
      "expect": {"verdict": "ALLOW", "rule_id": "archive-read-no-action"}
    }
  ]
}
```

### `invariants`

List of declarative data invariants.

```json example
{
  "invariants": [
    {
      "id": "inv-no-orphan-edges",
      "description": "Every edge connects two existing nodes.",
      "query": "MATCH ()-[r]->() WHERE startNode(r) IS NULL RETURN count(r) AS orphans",
      "pass_rule": {"metric": "orphans", "op": "==", "value": 0},
      "status": "certified"
    }
  ]
}
```

- `id` (required unique string), `description` (required string).
- `query` (required string): text in the target repository's own query language, stored for humans and never executed by the engine.
- `pass_rule` (required object): `{ "metric": str, "op": "==" | "!=" | ">=" | "<=" | ">" | "<", "value": int | float | str | bool }`.
- Invariant checking reads a rows mapping `{ "<invariant_id>": { "<metric>": value } }` and skips records with `status: "rejected"`.
- `canonical_source` (optional), `status` (required).

### `runtime_guards`

List of file-write guards checked by CLI and tool-boundary hooks.

```json example
{
  "runtime_guards": [
    {
      "path_glob": "vault/brain/**/*.md",
      "format": "frontmatter",
      "entity": "base_note",
      "status": "draft"
    }
  ]
}
```

- `path_glob` (required): repo-relative glob pattern. A `**/` segment matches zero or more directory levels (for example, `tools/**/*.py` matches `tools/x.py` and `tools/a/b/x.py`).
- `format` (required): `"frontmatter" | "json"`.
- `entity` (required): declared entity name (validated with inherited fields resolved).
- `canonical_source` (optional), `status` (required).
- **Matching & Failure Semantics:**
  - A record with `status: "rejected"` never matches.
  - A Write/Edit/MultiEdit to a path matching one or more non-rejected records must leave a file that validates against every matched guard's `entity` (with inherited fields resolved); failing any matched guard fails the write.
  - A contract that passes schema validation and has no `runtime_guards` guards no path.
  - A contract that fails JSON parsing or schema validation denies Write/Edit/MultiEdit inside its repository except to the contract file itself; paths outside the repository pass.

---

## Action Record Schema

The policy evaluator reads an **action record** with the following shape:

```json example
{
  "kind": "archive",
  "actor_identities": ["assistant"],
  "target_entity": "thread",
  "target_id": "thread-42",
  "fields": {
    "folder": "Archive"
  },
  "context": {
    "thread_has_new_email": false,
    "last_editor": "assistant"
  },
  "policy_id": "archive-read-no-action"
}
```

- `kind` (required string): action verb (for example `"archive"`, `"update"`, `"merge"`).
- `actor_identities` (required list of strings): identities held by the acting agent or user.
- `target_entity` (required string): entity class targeted by the action.
- `target_id` (required string): identifier of the target record.
- `fields` (required object): proposed field values or mutations; policy `constrained_fields` names keys of `fields`.
- `context` (required object): state read by policy applicability (for example `thread_has_new_email`, `last_editor`).
- `policy_id` (optional string): names the policy that allows the action. The policy must still apply to the action, and a deny or escalate policy that applies still wins.
- Policy `applicability` matches only `kind`, `target_entity`, and `context` keys.

---

## Closest-Match Refusal Hints

When a value fails validation against an allowed set (enum, lifecycle state, or term set):

1. Compute close matches using `difflib.get_close_matches(value, allowed)`.
2. When at least one close match passes the cutoff, return those close matches.
3. When no value passes the cutoff and the allowed set has 20 values or fewer, return every allowed value so the caller can self-correct without guessing.

---

## Automatic 3-Point Ontology Lifecycle

Every repository automatically initiates, evolves, and enforces its own isolated `domain-contract.json` across three integrated touchpoints — with zero shared cross-repo ontology files and zero manual bootstrap commands:

1. **`/spec-builder` (Specification & early domain capture):**
   - Captures domain concepts, entities, enums, lifecycles, and constraints into repository docs (`CONTEXT.md`, `docs/adr/`, specs, and templates).
   - `ontology_discover.py` extracts structured draft records from both tracked code/DDL/frontmatter and untracked non-ignored spec/doc files, while keeping unapproved guard candidates in `data_notes` rather than `runtime_guards`.
2. **`/plan-harden` (Initiation, reconciliation & true certification):**
   - Runs automatically on domain-touching plans in Claude Phase 1 (§1.3; skipped under `--quick`) and Codex Phase 4 (§4.0c; `## Phase 1 — SKIPPED` preserved verbatim). Skips cleanly on non-domain plans.
   - **Two-path non-symlink `$CONTRACT` resolution:** selects `$REPO/domain-contract.json` if it is a regular file inside `$REPO`, else `$REPO/.claude/domain-contract.json` if it is a regular file inside `$REPO` (never shadowing `.claude/domain-contract.json`), else `$REPO/domain-contract.json` on first initialization. Rejects symlinks pointing outside `$REPO` or at either candidate path.
   - **Init or in-place merge:** runs `python3 "$HOME/.claude/scripts/ontology_discover.py" --repo "$REPO" --output "$CONTRACT"` when missing, or `python3 "$HOME/.claude/scripts/ontology_discover.py" --repo "$REPO" --merge "$CONTRACT" --output "$CONTRACT" --report "$REPORT"` when present, then inspects `$REPORT` and reconciles any diffs against existing `status: "certified"` records.
   - **CAS-locked promotion with scenarios:** promotes every approved entity, enum, lifecycle, policy, and `runtime_guard` touched by the plan from `status: "draft"` to `status: "certified"` with positive + counterexample `scenarios` (keeping unapproved guard candidates in `data_notes`), writing manual edits through `write_contract_locked(path, text, expected_sha256, repo_root=repo)` under the parent-directory `flock` lock so concurrent merges cannot be lost.
   - **True certification gate:** requires all three commands to succeed before reporting certification:
     ```bash
     python3 "$HOME/.claude/scripts/ontology_cli.py" validate --contract "$CONTRACT"
     python3 "$HOME/.claude/scripts/ontology_cli.py" certify --contract "$CONTRACT" --json
     python3 "$HOME/.claude/scripts/ontology_cli.py" scan --repo "$REPO" --contract "$CONTRACT"
     ```
     specifically requiring `certify --json` to report `certified == true`, `scenarios.passed_count > 0`, and zero unpromoted `status: "draft"` entries among the plan's approved domain records.
3. **`SessionStart` advisory cache + global certified-only write guard:**
   - **Advisory cache (`hooks/domain-contract-bootstrap.py`, `SessionStart`):** performs a fast (< 200 ms) foreground check on git checkouts that have no committed contract and spawns a self-locked detached `--worker` to discover the checkout into an isolated external cache (`~/.cache/ontology-contracts/<key16>.json`, overrideable via `$ONTOLOGY_CONTRACT_CACHE_DIR`). Never writes inside the target repository working tree.
   - **Global certified-only PreToolUse guard (`hooks/domain-contract-guard.py`, `Write|Edit|MultiEdit`):** registered globally in Gearbox's `settings.json` with a fast shell skip when no repo contract exists. Strictly repo-file-only (`allow_cache=False`): never reads cached drafts and enforces **only** `status: "certified"` `runtime_guards` from `<repo>/domain-contract.json` or `<repo>/.claude/domain-contract.json`.

---

## Authoring Playbook (via `/grill-with-docs`)

Gearbox connects its existing `/grill-with-docs` grilling front door to `domain-contract.json` without adding a new top-level authoring skill. Both modes below keep human prose in `CONTEXT.md` and executable rules in `domain-contract.json`.

### Bootstrapping a repo ontology

Use this flow when a repository wants an executable domain contract for the first time, or when re-discovering after large schema changes.

1. **Discover a draft contract.** Run:
   ```bash
   python3 "$HOME/.claude/scripts/ontology_discover.py" --repo <repo>
   ```
   This emits a `status: "draft"` contract from existing code, schemas, and docs.
   - **First adoption:** review the output and save it as `<repo>/domain-contract.json`.
   - **Re-run on a repo that already has a contract:** pass `--merge <absolute path of the existing contract>` (use the root `domain-contract.json` when both root and `.claude/domain-contract.json` exist) so `certified` records and `rejected` tombstones survive, and save the reviewed merge result back to that same `--merge` path.
2. **Grill and certify with the owner.** Make every status and scenario edit in that contract file. Use `/grill-with-docs` to grill ambiguous concepts, relations, lifecycles, data notes, and policies top-down with the owner. Add positive and counterexample `scenarios`, set approved records to `status: "certified"` (a policy's separate `lifecycle` field stays `"active"`), and update `CONTEXT.md`.
3. **Run `validate` and `certify` from the target repo root.** Run:
   ```bash
   python3 "$HOME/.claude/scripts/ontology_cli.py" validate
   python3 "$HOME/.claude/scripts/ontology_cli.py" certify
   ```
   `certify` does not run `validate`, so run both to catch schema, lifecycle, or guard errors as well as contradictions and scenario failures. Without `--contract`, the CLI selects `domain-contract.json` at the repo root, else `.claude/domain-contract.json`. The CLI lives in the deployed Gearbox tree (`$HOME/.claude/scripts/ontology_cli.py`), not inside the target repo. Fix any validation, contradiction, or scenario failure before onboarding continues.
4. **Publish SQLite/SQL catalog metadata (`export-sql-catalog`) when SQL consumers need `agents_root` / `agents_notes`.**
   - Export the 5-table catalog from the target repo root with:
     ```bash
     python3 "$HOME/.claude/scripts/ontology_cli.py" export-sql-catalog --provider <name>
     ```
     (`<name>` must match `^[A-Za-z0-9_.-]+$`; default `--dialect` is `sqlite`, or pass `--dialect ansi` for ANSI SQL).
   - **Consumer split:**
     - **Direct SQL consumers** (`sqlite3` CLI or SQLite MCP) load the exported SQL via `load_sql_catalog_sqlite`, preferably into a dedicated catalog database; load into an owning database's schema-init/rebuild hook (for example `_create_schema` when rebuilds replace the SQLite file) only when the owning database establishes that Gearbox owns any existing `agents_*` tables. `load_sql_catalog_sqlite` checks column names only (not constraints, primary keys, or table ownership) before refusing a schema mismatch, and replaces only `WHERE provider = '<name>'` rows.
     - **RPC-only MCP servers** without SQL query verbs read `domain-contract.json` `data_notes` directly in Python rather than loading SQL catalog tables.
   - **Verify publication with provider-filtered queries:**
     ```sql
     SELECT provider, key, content FROM agents_root WHERE provider = '<name>';
     SELECT note_id, scope, target, kind, content, canonical_source FROM agents_notes WHERE provider = '<name>';
     ```
     Assert that `agents_root` returns at least one non-empty row and that the returned 6-field `(note_id, scope, target, kind, content, canonical_source)` rows match the contract's certified `data_notes` (mapping omitted `canonical_source` to `''`), so stale note content or scope from an older export cannot pass silently.

### Evolving an existing contract inline

When a design or domain decision changes during `/grill-with-docs`:

1. **Select the active contract path.** Edit `domain-contract.json` at the repo root if it exists, else `.claude/domain-contract.json` (the same precedence the CLI uses; when both exist, edit only the root file, because `validate` and `certify` check only that one).
2. **Update contract and glossary together.** Update the contract alongside `CONTEXT.md`, preserving existing record IDs, `certified` status on unchanged records, and `rejected` tombstones.
3. **Update scenarios, validate, and re-certify.** Add or update positive and counterexample `scenarios`, then run both `python3 "$HOME/.claude/scripts/ontology_cli.py" validate` and `python3 "$HOME/.claude/scripts/ontology_cli.py" certify` from the repo root as the final step and fix any failure.

---

## Onboarding Any Repo

Adopt `domain-contract.json` in four incremental steps:

1. **Discover.** Run `python3 "$HOME/.claude/scripts/ontology_discover.py" --repo <repo>` (adding `--merge <absolute path>` on re-runs), review the generated draft, and save it to `<repo>/domain-contract.json` (or the `--merge` path on re-runs).
2. **Grill & Certify.** Run `/grill-with-docs` to resolve concepts, enums, relations, lifecycles, data notes, and policies with the owner; add positive and counterexample `scenarios`; promote approved records to `status: "certified"` (keeping policy `lifecycle: "active"`) and update `CONTEXT.md`; run both `python3 "$HOME/.claude/scripts/ontology_cli.py" validate` and `python3 "$HOME/.claude/scripts/ontology_cli.py" certify` from the adopting repo root and fix any failure.
3. **Run `/repo-health`.** Verify that contract schema validation, certification, and static `scan` checks (enum duplication, canonical drift, and forbidden bare words) report cleanly.
4. **Activate write-time enforcement (`runtime_guards`).**
   - Add a `runtime_guards` record with a repo-relative `path_glob`, `format` set to `"frontmatter"` or `"json"`, the target `entity`, and `status: "certified"`.
   - Run both `python3 "$HOME/.claude/scripts/ontology_cli.py" validate` and `python3 "$HOME/.claude/scripts/ontology_cli.py" certify` from the adopting repo root and fix any failure.
   - `hooks/domain-contract-guard.py` is registered **globally** in Gearbox's `settings.json` (`matcher: "Write|Edit|MultiEdit"`, `timeout: 30`, `onFailure: "block"`, shell fast-path skips repos without a contract). Once `<repo>/domain-contract.json` (or `<repo>/.claude/domain-contract.json`) exists, new sessions automatically enforce that repo's own `runtime_guards` without editing `<repo>/.claude/settings.json`. In a repo with a contract, a guard timeout or crash already refuses the write, so add no per-repo copy of this hook: a second entry would run the guard twice on each write.
   - Verify both paths: a valid `Write` or `Edit` to a matching path succeeds, and an invalid `Write` or `Edit` to the same path is denied with a reason naming the violated rule or field.

### JSON Schema Export (`export-schema --entity`)

For external tools or callers that accept JSON Schema (for example editors, form validators, or structured-output interfaces), export an entity's strict schema with:

```bash
python3 "$HOME/.claude/scripts/ontology_cli.py" export-schema --entity <entity>
```

`export-schema` is an interoperability export for JSON Schema consumers — it is **not** a write guard and does not replace `runtime_guards` or the PreToolUse hook.

### Tier-2 Adopter Checklists

- **example-service**
  - Encode biometric units and numeric bounds (`minimum`, `maximum`, finite `number` types) on measurement entities, with `unit_rule` and `grain_warning` entries in `data_notes`.
  - Add `invariants` covering silent-ingest health (expected row counts, unit-consistency ratios, and zero-silent-drop checks).
  - Add positive and counterexample `scenarios` for out-of-range, non-finite, and wrong-unit inputs.
- **example-site**
  - Model lesson, pack, and belt manifests as `entities`, with canonical `enums` for belt/pack tiers and `relations` linking lessons to packs.
  - Add `runtime_guards` (`format: "json"` or `"frontmatter"`) over manifest `path_glob`s and verify both valid and invalid writes after per-repo hook registration.
  - Export any approved progression state machines via `/state-machine-audit` into `lifecycles`.

### Optional Enterprise SQL / BI Mapping Note

For enterprise SQL warehouses and BI semantic layers, `domain-contract.json` maps cleanly onto existing warehouse metadata without vendor lock-in:

- `entities[].sql_table` and `entities[].row_filter` map to physical warehouse tables, schemas, and default active-row predicates.
- `relations` capture certified join keys, direction, and multiplicity.
- `measures` capture canonical metric expressions, units, time grains, and zero/null semantics.
- `data_notes` carry table- and column-level caveats (`grain_warning`, `join_warning`, `time_policy`, `source_caveat`, `business_definition`).
- `python3 "$HOME/.claude/scripts/ontology_cli.py" export-sql-catalog --dialect ansi --provider <name>` emits the 5-table catalog (`agents_root`, `agents_tables`, `agents_columns`, `agents_joins`, `agents_notes`) for SQL and BI consumers.

### Explicit Non-Goals

- **Never apply rigid LLM ingest schemas or write-blocking guards in example-project.** Keep example-project capture and ingest flexible; use `domain-contract.json` there for enums, edge types, query/merge policies, data notes, and invariants.
- **Leave frozen example-bot alone.** Do not onboard frozen or maintenance-only repositories.
