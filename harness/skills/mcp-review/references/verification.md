# Verification

## Common test

Use the repository's existing tests and an isolated fixture. Identify the expected outcome from the fixture or backing service.
Capture the user request, expected result and allowed effects before running the baseline.
Repeat the same journey after a change or record it as a proposed test. Use synthetic data for every comparison.

1. Inspect the built launcher and startup settings. For stdio, keep protocol output separate from diagnostics.
2. Use the repository client or MCP Inspector. Check the installed help before choosing flags.
   Exercise supported discovery, initialization, negotiated version and advertised capabilities on each route.
   Force each supported version independently. An automatic fallback can conceal a failed upgrade.
3. List every page in one consistent context. Compare tool names, descriptions, schemas, hints, permissions and actual dispatch.
   Try an authorized case and a denied case with test identities. A hidden tool must still reject an unauthorized direct call.
4. Call the tool and examine its effect. Compare text, structured data and the backing state.
   Verify required and optional fields, empty results, pagination, truncation, provenance and actionable failures.
5. Plant a known wrong answer or stale schema. Confirm the check detects it. Repeat after interruption and recovery.
   Include errors, skips, unavailable clients and cases at limits beside results. Separate observed tokens, bytes, calls and time.

## Optional local catalog comparison

From the skill directory, run `python3 scripts/mcp_catalog.py before.json after.json`.
Omit the second file for an inventory. Use only sanitized, local `tools/list` responses.
Each file holds a result object, a JSON-RPC success envelope or an ordered JSON array of those pages.
Preserve cursor presence when sanitizing. Supply every page from the same principal, scope and release.

The script prints names, missing metadata and changed top-level fields. Tool names can be private.
A missing optional hint or output schema is a review candidate. Check the actual side effect.
Exit 2 means the input could not be compared. Check for an error response, a duplicate name or an incomplete capture.
The script cannot verify cursor continuity, schema compatibility or client behavior. Confirm each difference with a call.

## Select the applicable checks

| Surface | Evidence to collect |
|---|---|
| Identity and access | Test the most restricted role, cross-account isolation and revocation. Check consent, audit failure and redaction in errors, logs, resources and UI. |
| Remote service | Check current authorization requirements, token audience, scopes, origin, expiry and rejection of token forwarding. Keep secrets out of traces. Network reachability grants no authority. |
| Tool quality | Compare the correct action, a near miss and a no-tool prompt. Record skipped filters, missing citations, wrong tool choices and unnecessary round trips. |
| Updates | Exercise add, rename, removal and schema-only changes. Test cache scope, refresh, reconnect and rollback. Never retry an uncertain mutation blindly. |
| Client requests | Check negotiated support for sampling, roots and elicitation. Verify consent and limits. Enforce file access separately from the list of roots. |
| Prompts and discovery | Check arguments, completion and role visibility. Compare direct selection with search or deferred loading on a realistic catalog. |
| Apps and resources | Test plain text first, then the optional view. Limit resources and network access. Treat retrieved content as data. Recheck access on drill-down. |
| Clarification | Verify decline, cancellation and expired input. Bind follow-ups to the original caller and intent. A form response alone cannot grant new authority. |
| Tasks and events | Establish a measured need. Test cancellation, restart, expiry, authorization, duplicate delivery, missed events and a synchronous or pull fallback. |
| Automation | Confirm the permissions for unattended sessions. Preserve workflows that intentionally expose no tools. |
| Client installation | Compare a clean install, upgrade, disabled feature and rollback. Test each real client separately from simulations and generic protocol checks. |

## If files enter or leave the service

Follow one explicitly selected copy from origin through a private receipt to an authorized read or a named failure.
Separate direct file data, staged targets, a connector download, an API file reference and a manual export.
Check actual bytes, type, size, batch limits, provenance, transformations and expiry. Never trust model-supplied paths or URLs.
For staged uploads, bind each target to the user, operation and destination. Reauthorize at finalization.
Test interruption, partial batches, replay and expired targets. Unconfirmed bytes must stay out of search.
Trace parsing, quarantine, indexing and retrieval. Compare the retrieved content and access rules with the source.
Distinguish a transfer receipt from a searchable record. Check duplicates and retries against the actual number of records.
Make the first status read unavailable after both a successful job and a failed job.
Compare each importer’s saved outcome with the actual write. A missing status alone proves neither success nor failure.
Test the same file loose and inside a more restricted parent, in both orders. Check discovery after deduplication and rebuild.
When a second import reuses an original, fail the write that links it to the new record.
Download the first copy before and after a retry. Compare both downloads byte for byte with the original fixture.
Preserve originals. Recheck download and preview permissions. Keep temporary URLs out of logs.

## Skills and plugins

Map each user workflow to an existing guide, a missing guide or a reason to keep it local.
Do this even when the server lists no skills.
Distinguish a local guide lookup, native skills served over MCP and a client-installed plugin.
Verify the advertised extension, `skills/list`, `skills/get` and authorized `resources/read` calls against the relevant specification.
Record discovery, content read and actual use separately. Give the client a realistic request without naming the guide.
Check which guide it used and what action it took. Repeat the request with tools alone.
Check supporting files, digests and cache refresh. Test policy restrictions before claiming client support.
Install once. Update instructions, add a skill, change its description, then remove or rename it.
Count commands by underlying skill across namespaces. Invoke the selected copy and check its actual content.
Check for duplicate visible copies. Test updates without plugin reinstallation on a native route and a working fallback elsewhere.
Preserve independent setup and recovery. Do not promise that MCP installs full plugins.
