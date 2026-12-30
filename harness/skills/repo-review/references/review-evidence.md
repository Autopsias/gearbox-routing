# /repo-review — Read-Only Evidence Packet & Egress Controls

## Contents

- [Purpose](#purpose)
- [Version binding and integrity](#version-binding-and-integrity)
- [Host checks and untrusted repositories](#host-checks-and-untrusted-repositories)
- [Coverage, partitioning, and visible gaps](#coverage-partitioning-and-visible-gaps)
- [Exclusions and untrusted-data framing](#exclusions-and-untrusted-data-framing)
- [Trusted Gearbox destination authorization](#trusted-gearbox-destination-authorization)
- [Private workspace and cleanup](#private-workspace-and-cleanup)

---

## Purpose

`skills/repo-review/scripts/review_packet.py` builds one read-only evidence packet from the
frozen reviewer selection and thinking level (shared or one per model) returned by
`skills/repo-review/scripts/review_selection.py`. Every reviewer receives evidence from the
exact same repository version. Private material never leaves approved destinations.

The packet builder and its helper modules (`review_packet_policy.py`, `review_packet_scan.py`,
`review_packet_fs.py`, `review_packet_tree.py`, `review_packet_git.py`, `review_packet_cmd.py`,
`review_packet_checks.py`, `review_packet_coverage.py`, and `review_packet_types.py`) are
stdlib-only with no hard imports of `skills/plan-execute/scripts/`.
Standalone public base installs enforce the same fail-closed controls.

## Version binding and integrity

- **Pinned root identity**: `build_evidence_packet()` opens the canonical target directory from
  `/` step-by-step with `O_DIRECTORY | O_NOFOLLOW` and binds its `(st_dev, st_ino)` into
  `snapshot_digest` and `packet_digest` (without emitting raw local device/inode numbers into
  reviewer payloads). Swapping `target_root` to a symlink or different directory fails closed.
- **Git repositories**: binds `HEAD` commit SHA, short SHA, branch, dirty state, untracked
  paths, a `git_status_digest` covering raw `HEAD`, `git status --porcelain=v1 -uall -z`, and
  `git ls-files --stage -z`, detected nested projects (including nested `.git` directories and
  submodules), the observed file list, the uncapped non-`.git` tree manifest digest and entry
  count, and the full-file SHA-256 hash of every included file (including tracked dirty edits and
  untracked files). Git inspection failures record an explicit `git_inspection` gap in
  `unavailable_proof` and mark the snapshot dirty instead of masquerading as clean or non-Git.
- **Non-Git projects**: binds included files directly by relative path and streaming SHA-256
  hash, plus the uncapped tree manifest digest, pinned root identity, `snapshot_digest`, and
  `packet_digest`. Rejects repositories that gain a `.git` marker after build.
- **Uncapped manifest & streaming reads**: file collection checks remaining `max_packet_bytes`
  before opening each file and streams in 64 KiB chunks, keeping only up to `max_file_bytes` in
  memory while hashing the full file. `verify_packet_integrity()` recomputes both digests, verifies pinned root identity (before and
  after Git inspection), re-runs the full isolated Git snapshot (rejecting drift in `HEAD`,
  branch, dirty state, untracked paths, or `git_status_digest` staging/index entries), walks the
  entire non-`.git` tree uncapped (including `SKIP_DIRS` and entries beyond `max_files`,
  recording `(mode, size, ino, mtime_ns, ctime_ns, readlink)` for non-directories and
  `(rel, "dir")` for directories), and re-hashes every bound file with streaming 64 KiB reads. `file_hashes` and `unavailable_proof` use
  immutable `MappingProxyType` views.

## Host checks and untrusted repositories

`skills/repo-review/scripts/review_packet_checks.py` and `skills/repo-review/scripts/review_packet_cmd.py`
enforce two postures:

- **Untrusted (`--trust-mode untrusted`, default)**: stays strictly static (`E0`). Zero
  target commands execute, and `unavailable_proof` records the static-only posture.
- **Trusted (`--trust-mode trusted`)**: resolves executables strictly outside the target
  repository from a sanitized `PATH` (excluding relative and world-writable directories;
  accepting explicit paths only when equal to `sys.executable`), validates every flag, value,
  and relative target path against strict allowlists (rejecting shell metacharacters, `@arg`
  files, `--collect-only`, mutating flags such as `--fix`, non-allowlisted flags/values, spoofed
  venv symlinks, and parent traversal), and runs once in a private temporary copy strictly
  outside the target repository. For `pytest`, the runner injects `-o addopts=` (neutralizing
  repository `pytest.ini`/`pyproject.toml` collection-only or output-path options), redirects
  cache and `basetemp` into the private workspace, and writes a private `--junitxml` report
  parsed with `O_NOFOLLOW` and `DOCTYPE`/`ENTITY` rejection. Behavioral runners prove execution
  only when `executed_tests > 0` (`tests - skipped` from JUnit XML for `pytest`, or structured
  runner counts for other allowlisted test runners); exit-0 runs with zero executed tests (such
  as `conftest.py` forcing `collectonly` or all-skipped suites) record `status="no_tests_executed"`
  and `unavailable_proof`, never `passed`. The isolated copy is built through pinned `dir_fd` `O_NOFOLLOW`
  traversal and copies **regular non-symlink files only** (zero symlinks, zero `.env*` files,
  zero FIFOs/special files; omitted link/special counts appear in `unavailable_proof`).
  Candidates beyond `max_checks` record `check_candidate_limit` in `unavailable_proof`. Check
  summaries emit structured metadata only (status, exit code, numeric counts, line counts) and
  withhold raw logs.
- **Shadow-`GIT_DIR` isolated Git inspection**: `review_packet_git.py` resolves `git` from a
  sanitized `PATH` outside the target repository, validates `.git/config` syntax via
  `git config --file` (without `--includes`), rejects symlinked `.git` entries, bare repos,
  unsupported format-1 extensions, and unverified external `gitdir:` pointers, and runs every
  `git` command (including `repo_inventory.scan_repo`'s `git` calls) against a private `0o700`
  shadow `GIT_DIR` containing only allowlisted format/case keys (never loading repo `config`,
  `include.path`, `hooks`, `info/attributes`, or `config.worktree`) plus `--ignore-submodules=all`.

## Coverage, partitioning, and visible gaps

Every packet tracks:

1. **User cases**: expected vs. observed outcomes for normal and failure paths. Baseline normal
   and failure cases are always derived from trust posture and actual check outcomes. Explicit
   caller-supplied user cases never replace derived cases or omit required kinds; each is
   validated against `trust_mode` and executed checks (downgrading `verified` to `static_only`
   in untrusted mode, `failed` when any behavioral check failed, or `unverified` unless backed by
   a matching passing behavioral check with `executed_tests > 0` and zero failed or incomplete
   behavioral checks). `build_dimension_coverage()` re-validates supplied user cases directly.
2. **Areas**: every top-level module from `skills/repo-review/scripts/repo_inventory.py` plus
   independent `AreaCoverage` entries for every detected nested project, with included, omitted,
   and truncated counts and assigned partition indices. Files beyond `max_files` are recorded in
   `omissions` (as their exclusion category or `file_cap_exceeded`) without opening them so
   every manifest file is accounted for in area coverage.
3. **All seven dimensions**: Purpose and effectiveness, Architecture, Code quality,
   Efficiency, Robustness, Engineering practices, and Evolution and improvement. Coverage is
   derived per dimension from dimension-specific evidence and user-case status; static-only
   dimensions (`E0`), failed or incomplete behavioral checks, and unverified paths never report
   `covered`.
4. **Visible gaps**: explicit `truncations`, `omissions`, and `unavailable_proof` arrays.
5. **Area partitions**: source sets partition within strict `partition_byte_budget` bounds
   (splitting oversized areas across partitions when needed). Attached `cross_module_examples`
   from neighboring areas are capped to the remaining UTF-8 byte budget and included in
   `AreaPartition.total_bytes`.

## Exclusions and untrusted-data framing

All target file reads split relative paths strictly on the host separator (never rewriting POSIX
literal `\` to `/`), reject `.git` path segments, leading/trailing slashes, and empty/`..`
segments, and traverse every directory from `/` and the leaf via `dir_fd` with
`O_DIRECTORY | O_NOFOLLOW` / `O_NOFOLLOW | O_NONBLOCK` and `fstat` `(st_dev, st_ino)` matching,
preventing root/ancestor symlink escapes and FIFO blocking. In serialized reviewer payloads,
all repository file contents and cross-module excerpts live strictly inside `untrusted_repo_data`
(with `untrusted_data: true` on every entry), while `partitions` carry metadata references only
and `trust_boundary` explicitly frames all repository content, paths, check commands, user-case
references, omissions, unavailable-proof entries, and revision metadata as untrusted data.

Mandatory exclusions (recorded in `omissions`, never included in outbound bytes):

- **Sensitive paths**: `.git`, `.env*`, credential directories (`.aws/`, `.ssh/`, `.gnupg/`, `.kube/`),
  private keys (`*.pem`, `*.key`, `*.p12`, `*.pfx`, `id_rsa*`, `id_ed25519*`), `settings.local.json`.
- **Raw logs**: `*.log`, `*.jsonl`, `*.ndjson`, `logs/`, `.pytest_cache/`.
- **Invalid links**: escaping symlinks, broken symlinks, symlinks, and non-regular files.
- **Prior findings**: `_evidence/`, `*findings*`, `review-report*`, `.review-cache/`.
- **Conversation history**: `transcript*.jsonl`, `conversation_history*`, `chat_history*`, `.claude/projects/`.

## Trusted Gearbox destination authorization

`load_trusted_policy(routing_path, target_root=...)` requires `target_root`, reads
`model-routing.yaml` strictly outside `target_root` and its enclosing Git checkout via
`O_NOFOLLOW` traversal from `/`, parses it through the strict `review_yaml.py` parser reading
only `codex_peer.data_sensitivity_guard` with exact canonical path matching (no case folding,
no out-of-guard grants, no inline comment leakage), and binds the policy file's SHA-256 digest
and target root. `verify_policy_provenance()` re-reads the live policy file on disk before every
send and fails closed if the file is unreadable, changed, forged, or inside the target.

`dispatch_evidence_packet(packet, policy, transport)` and its scan/authorization helpers accept
**no** caller overrides for sensitivity verdict, scanner executable, deny terms, or clock date.
Expiry checks use the fail-closed host date (later of local and UTC calendar date). For each
recipient, dispatch executes in strict order: (1) destination allowlist, live policy provenance,
and integrity check; (2) serialize and scan the exact outbound bytes with the confidential
denylist and host `gitleaks`; (3) run live `scan_repo_sensitivity()` per recipient (pinned
`root_fd`, recording `checked_date` on the fail-closed host clock and failing closed if the date
changes mid-scan, `.env*` walk, streaming 64 KiB overlap denylist scan over all non-skipped
regular files with a fail-closed 64 MiB hard cap and filename matching, and `gitleaks dir` with
`--ignore-gitleaks-allow`, a trusted default config, an empty ignore file, and root-identity
verification before and after); (4) re-verify full uncapped packet integrity (including pinned
root identity, full Git snapshot and staging digest, tree manifest, and bound file SHA-256s);
(5) call `authorize_destination()` immediately before `transport.send()`, which re-reads live
policy provenance from disk, checks `checked_date == current_date_iso()`, evaluates opt-in expiry
against the live host date, and confirms the calendar date did not roll over before returning.

| Repository state | `current_session` | `anthropic` | `openai` | `google` | `zai` |
|---|---|---|---|---|---|
| Clean (0 `.env*`, 0 non-allowlisted `gitleaks`, 0 confidential-denylist hits) | Allowed | Allowed | Allowed | Allowed | Allowed |
| Restricted (`.env*`, secret, or confidential hit) | Allowed (local) | Unexpired `anthropic_egress_opt_ins` only (denied by default, 0 bytes) | Unexpired `egress_opt_ins` only | Unexpired `google_egress_opt_ins` only | Denied (fail-closed; never inherits `anthropic` or `openai` opt-ins) |
| Unknown/stale/mismatched policy / missing or untrusted `gitleaks` / scan error / denied outbound bytes / changed evidence | Denied (0 bytes) | Denied (0 bytes) | Denied (0 bytes) | Denied (0 bytes) | Denied (0 bytes) |

A `client_model_approvals` line in the trusted `model-routing.yaml` (one per client, no end
date) is the one exception to the restricted row. When the only findings are names on that
line, the vendors on it are allowed (`client_model_approved`), for the outbound bytes too.
All denylist terms are collected, so an approved name never hides another term. The line
never clears `.env*`, `gitleaks` findings, a scan error, the generic marks, a name that is
not on it, or `zai`.

## Private workspace and cleanup

`PrivateWorkspace` allocates private `0o700` temporary directories outside the target
repository and removes them in `__exit__` on normal completion, runtime failure, and
cancellation (`KeyboardInterrupt`).
