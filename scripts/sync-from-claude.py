#!/usr/bin/env python3
"""sync-from-claude.py — manifest-driven export pipeline (PKG-02).

Copies the PUBLISHABLE surfaces of the PRIVATE SOURCE REPO into this repo's
harness/ tree, applies deterministic scrub transforms, stamps the export with
SYNCED-FROM provenance, then runs two independent scan layers over the WHOLE
Gearbox working tree (not just the copied subtree) before declaring green.
Nothing here ever pushes or commits — that stays a manual, reviewed step.

THE SOURCE IS THE SOURCE REPO, NOT THE DEPLOY TARGET:
The three tiers are  a PRIVATE SOURCE clone (the edit surface)  ->
~/.claude (DEPLOY TARGET, fast-forward only)  ->  this repo (PUBLIC EXPORT).
`--source` is REQUIRED and must name the source clone; SYNCED-FROM records
that repo's commit. There is no default, for the same reason the manifest has
no default path: a default would have to name one person's private layout.
Exporting from ~/.claude instead would stamp provenance against a tree that
only ever mirrors the source and additionally carries un-exportable runtime
state (projects/*/memory/**, _plans/**, caches). `--claude-home` is kept as a
deprecated alias so older runbooks still work.

WHAT THIS SCRIPT WRITES — harness/ ONLY (standing export policy):
claude/ is HAND-MAINTAINED (genericized EXAMPLE routing profiles, never real
calibration data or client names) and is refreshed as its own separately
reviewed step. This script never touches it.

WHY THE MANIFEST IS AN EXTERNAL INPUT (adv-codex-manifest-leaks):
The manifest holds confidential values as data, so it must not live in a
public repo. This script takes --manifest POINTING OUTSIDE this repo and
HARD-FAILS if the resolved manifest path is inside the Gearbox worktree. Only
a fake-placeholder schema example (sync-from-claude.manifest.example.json,
committed alongside this script) may ever live in Gearbox.

WHY THE SCRUB RULES ALSO LIVE IN THE MANIFEST (s06-fix, findings 1+2):
A scrub rule's MATCH SOURCE is the confidential value. A published rule that
rewrites a literal into a placeholder re-publishes that literal one directory
up from the file it cleans — and it does so in the very file every gate used
to exempt by name. So this script carries the MECHANISM and the manifest
carries the STRINGS. There are now ZERO scan exemptions: both layers cover
100% of the tree, this file included.

SCAN SCOPE (adv-codex-scan-whole-repo):
Both scan layers run over the ENTIRE Gearbox git worktree, not just
harness/. This session and its neighbor (s07) also touch changelog/docs/
install-surface files outside harness/ — sensitive strings can leak through
those paths too, so the gate must not be subtree-scoped.

MODULES: this file is the CLI, the copy step and the orchestration;
sync_scrub.py holds the rewrites and sync_scan.py the scan layers. The names
the tests and hooks use are re-exported here.

TWO SCAN LAYERS (hard-fail on any hit, no soft-fail path):
  1. Secrets: gitleaks (using THIS repo's committed .gitleaks.toml, not
     gitleaks defaults, and NOT gitleaks's default --no-git file-system mode
     which skips dotfiles) if installed; else `semgrep --config p/secrets`;
     else this script prints a loud, unmissable gap and still hard-fails
     (never a silent skip) unless --allow-missing-scanner is passed for local
     iteration.
  2. Blocked-pattern grep: every regex in the manifest's blocked_patterns,
     grep -rniE across the whole tree (respecting .gitignore via git
     ls-files, so runtime-cache junk doesn't produce noise) — any hit is
     printed as file:line and is fatal.

PROVENANCE — SPLIT BY TIER (s06-fix3 item 1):
harness/SYNCED-FROM used to stamp the SOURCE REPO'S COMMIT SHA into the public
repo on every sync. Nobody reading this repo can resolve that SHA, so it was
never provenance a public reader could act on — it was a permanent, unique
token correlating this repo to a private history, republished on every export.
So the two audiences are now served separately:

  PUBLIC  harness/SYNCED-FROM carries only what a public reader can act on —
          the export date and the pipeline contract version. Its shape is
          enforced by check_provenance_stamp() as a KEY ALLOWLIST, so a
          re-added SHA (or any other new field) is a scan hit, at pre-push too.
  PRIVATE the source revision, whether it was the authoritative pushed SHA or
          a local-HEAD fallback, and whether the source worktree was dirty, are
          appended to an operator-side JSONL ledger written NEXT TO THE
          MANIFEST — the external, private-tier location that already exists
          for exactly this class of data. Join key to the public stamp is the
          timestamp: ledger `exported_at` == SYNCED-FROM `exported_at`.

So "which source revision produced this export?" is still answerable by the
operator, and unanswerable from the public repo alone. The public
stamp is written BEFORE the scans, so they inspect the exact published bytes;
the ledger row is appended only AFTER build_catalog.py and every scan layer are
green, so a failed run never leaves a ledger row (re-run the sync after fixing
it). Ledger writes are fail-closed: if the ledger cannot be written the run
exits 2.

IDEMPOTENCY: re-running with no upstream source changes produces an empty diff
in harness/ (SYNCED-FROM's exported_at timestamp is the only field allowed to
differ run-to-run; compare with `git diff -- harness/ ':!harness/SYNCED-FROM'`
if you want a byte-exact check).

ponytail: no daemon, no git hook wiring here — this is a single manually-run
script + one external manifest file. A future skill wrapper (e.g. a
"/harness-sync" slash command) would hook in right at main()'s argument
defaults; nothing about this script's contract needs to change for that.

Usage:
  sync-from-claude.py --manifest PATH --source DIR [--repo-dir DIR]
                       [--private-commit SHA] [--allow-missing-scanner]
                       [--scan-only]

Exit codes: 0 = synced + both scan layers green, or OVERALL: INCOMPLETE when
--allow-missing-scanner skipped the secret scan (not publishable). 1 = scan layer found a hit
(secrets or blocked pattern) — always fails closed. 2 = structural/tooling
failure (bad manifest, manifest inside repo, missing source path, scanner
absent without --allow-missing-scanner).
"""
from __future__ import annotations

import argparse
import datetime
import json
import re
import shutil
import signal
import subprocess
import sys
from pathlib import Path

# The siblings live next to this file; tests load it by path, so sys.path may lack it.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from sync_scan import (  # noqa: E402
    FORBIDDEN_COMMIT_TRAILERS,  # noqa: F401 — re-exported
    PROVENANCE_LEDGER_NAME,
    _compile_blocked,
    check_provenance_stamp,  # noqa: F401 — re-exported
    parse_push_refs,
    run_blocked_pattern_scan,
    run_outgoing_object_scan,
    run_secret_scan,
    verified_bytecode,  # noqa: F401 — re-exported
)
from sync_scrub import (  # noqa: E402
    DEST_RENAMES,
    TARGETED_TRANSFORMS,
    SyncError,
    _scrub_claude_md,  # noqa: F401 — re-exported
    apply_scrub_rules,  # noqa: F401 — re-exported
    check_settings_hooks,  # noqa: F401 — re-exported
    compile_scrub_rules,
    fatal,
    hook_file_refs,  # noqa: F401 — re-exported
    load_manifest,
    mirror_public_files,
    prune_settings_hooks,
    scrub_tree,
    settings_hook_exclude,
    to_deployed_consumer_paths,  # noqa: F401 — re-exported
    to_task_tokens,  # noqa: F401 — re-exported
)

SCAN_STATUS_REL = "_scan-status.json"  # written by caller (sync-and-scan wrapper) if requested

# Bumped when the SHAPE of what this pipeline produces changes (what it copies,
# what it scrubs, what it stamps). Published in harness/SYNCED-FROM so a reader
# can tell which export contract produced the tree they are looking at. It is a
# property of this script, not of any deployment — it discloses nothing.
PIPELINE_VERSION = "3"


# ---------------------------------------------------------------------------
# Copy (publish + scrub-then-publish entries only)
# ---------------------------------------------------------------------------

def _parse_rel_path(raw_path: str) -> str:
    # Manifest paths carry human-readable suffixes like " (symlink -> ...)",
    # " (other files)", or " (69 of 70 top-level .md files, all except
    # ingest.md)" — strip to the real filesystem path (the part before " (").
    return raw_path.split(" (")[0].strip()


def _parse_excluded_children(raw_path: str) -> list[str]:
    """Extract filenames named as an exception in a directory-bucket entry's
    prose, e.g. "commands/ (69 of 70 top-level .md files, all except
    ingest.md)" -> ["ingest.md"]. These are files this directory-level
    'publish' bucket must NOT actually include (they have their OWN
    private-never entry elsewhere in the manifest) — a naive whole-directory
    copytree would otherwise ship them anyway.
    """
    excluded = []
    for m in re.finditer(r"except\s+([A-Za-z0-9_.\-]+(?:/[A-Za-z0-9_.\-]+)*)", raw_path):
        excluded.append(m.group(1))
    return excluded


def copy_entries(manifest: dict, source_dir: Path, harness_dir: Path, scrub_rules: list) -> list[str]:
    entries = manifest["entries"]
    private_never_rel_paths = {
        _parse_rel_path(e["path"]) for e in entries if e.get("verdict") == "private-never"
    }

    # s06: the PROJECTED_SOURCES special-case (plugins/installed_plugins.json ->
    # a hand-authored recommended-plugins.md) is RETIRED. That file is runtime
    # state and is not tracked in the source repo, so the projection could only
    # ever fire by accident — e.g. someone re-pointing --source at the deploy
    # target — and when it did it published the operator's PRIVATE marketplace
    # plugins by name (s06 finding SC-08). A leak-capable path with no remaining
    # caller is not worth keeping armed.
    PROJECTED_SOURCES: set[str] = set()

    # Check every source before the first copy: a stop mid-loop left earlier
    # entries copied into harness/ with no scan run over them (2026-11-19).
    missing = [
        f"{(source_dir / _parse_rel_path(e['path'])).resolve()} (entry: {e['path']})"
        for e in entries
        if e.get("verdict") in ("publish", "scrub-then-publish")
        and _parse_rel_path(e["path"]) not in PROJECTED_SOURCES
        and not (source_dir / _parse_rel_path(e["path"])).resolve().exists()
    ]
    if missing:
        raise fatal(
            "manifest entry source path does not exist, nothing copied: " + "; ".join(missing)
            + ". A relative symlink resolves against the --source folder's parent,"
            " so put the source checkout directly in your home folder."
        )

    copied: list[str] = []
    for entry in entries:
        verdict = entry.get("verdict")
        if verdict not in ("publish", "scrub-then-publish"):
            continue  # private-never entries are never touched by this script
        raw_path = entry["path"]
        rel_path = _parse_rel_path(raw_path)
        if rel_path in PROJECTED_SOURCES:
            continue  # never copied verbatim; the set is empty since s06
        excluded_children = _parse_excluded_children(raw_path)
        src = (source_dir / rel_path).resolve()
        if not src.exists():
            raise fatal(f"manifest entry source path does not exist: {src} (entry: {raw_path})")
        dest_rel = DEST_RENAMES.get(rel_path, rel_path)
        if rel_path in DEST_RENAMES:
            stale = harness_dir / rel_path
            if stale.is_file() or stale.is_symlink():
                stale.unlink()
        dest = harness_dir / dest_rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        if src.is_dir():
            if dest.exists():
                shutil.rmtree(dest)
            # Never ship compiled bytecode (2026-08-15). A plain copytree
            # carried `__pycache__/*.pyc` into harness/, and those are not
            # source: they are machine-generated, they go stale against the
            # .py beside them, and their high-entropy bytes tripped two
            # `aws-access-token` findings in the secret scan — false
            # positives that would have failed the export, and whose
            # non-UTF-8 content also crashed the scanner's own log decode.
            shutil.copytree(
                src, dest, symlinks=False, dirs_exist_ok=True,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
            )
            for p in dest.rglob("*"):
                if p.is_file():
                    p.chmod(p.stat().st_mode | 0o200)  # ensure owner-writable regardless of source perms
            # Directory-bucket "all except X" entries: remove the excepted
            # file/dir from the copy immediately (belt) — the private-never
            # sweep below is the suspenders in case this misses a naming
            # variant.
            for child_name in excluded_children:
                child_path = dest / child_name
                if child_path.is_file():
                    child_path.unlink()
                elif child_path.is_dir():
                    shutil.rmtree(child_path)
        else:
            shutil.copy2(src, dest)
            dest.chmod(dest.stat().st_mode | 0o200)
        copied.append(dest_rel)

    # Apply targeted, hand-authored transforms to every file this script knows
    # needs one — regardless of which coarse bucket (publish vs
    # scrub-then-publish) the manifest happened to file it under. The manifest
    # is the source of what to copy; TARGETED_TRANSFORMS is the authoritative
    # source of what to rewrite once copied.
    for rel_path, fn in TARGETED_TRANSFORMS.items():
        dest = harness_dir / DEST_RENAMES.get(rel_path, rel_path)
        if not dest.is_file():
            continue
        text = dest.read_text(encoding="utf-8")
        new_text = fn(text)
        if new_text != text:
            dest.chmod(dest.stat().st_mode | 0o200)
            dest.write_text(new_text, encoding="utf-8")

    # Fail-closed check: every scrub-then-publish manifest entry must be
    # covered by one of three known-adequate mechanisms — a structural
    # transform (TARGETED_TRANSFORMS), a path-scoped manifest scrub rule, or
    # the tree-wide manifest rules (scrub_tree, run by the caller right after
    # this function). GENERIC_SCRUB_SUFFICES lists the entries whose manifest
    # `transforms` are purely a personal-path/pointer rewrite mechanical
    # enough for the blanket pass; anything else uncovered is a structural gap
    # and must fail loudly, never ship unscrubbed.
    path_scoped = {scope for _rx, _repl, scope in scrub_rules if scope}
    GENERIC_SCRUB_SUFFICES = {
        "skills/plan-builder/scripts/test_schema_hardening.py",
        "skills/plan-execute/scripts/test_structural_gate.py",
        "skills/routing-update/SKILL.md",
        # s06: fixture paths embed a real project name; PATH_SCRUB_RULES'
        # tree-wide pass rewrites it, no targeted function needed.
        "scripts/test_gearbox_classify.py",
    } | PROJECTED_SOURCES
    unhandled = [
        _parse_rel_path(e["path"])
        for e in entries
        if e.get("verdict") == "scrub-then-publish"
        and _parse_rel_path(e["path"]) not in TARGETED_TRANSFORMS
        and _parse_rel_path(e["path"]) not in path_scoped
        and _parse_rel_path(e["path"]) not in GENERIC_SCRUB_SUFFICES
    ]
    if unhandled:
        raise fatal(
            "scrub-then-publish entries with no implemented transform (fail-closed, "
            f"never ship unscrubbed): {unhandled}. Add a manifest scrub_rules entry "
            "scoped to that path, or a structural function to TARGETED_TRANSFORMS."
        )

    # SAFETY NET (suspenders): hard-remove any dest path that corresponds to a
    # private-never manifest entry, in case a directory-bucket copy included
    # it despite the exclusion parse above (e.g. an unrecognized "except"
    # phrasing). This must never be the ONLY defence — the exclusion parse
    # above is the primary one — but a copy that ships a private-never file
    # is exactly the failure this whole script exists to prevent.
    for rel_path in private_never_rel_paths:
        victim = harness_dir / rel_path
        if victim.exists():
            if victim.is_dir():
                shutil.rmtree(victim)
            else:
                victim.unlink()
            print(f"REMOVED private-never path that leaked via a directory bucket: {rel_path}", file=sys.stderr)

    return copied


# ---------------------------------------------------------------------------
# Provenance stamp
# ---------------------------------------------------------------------------

def git_head(repo: Path) -> str | None:
    try:
        out = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "HEAD"],
            capture_output=True, text=True, check=True,
        )
        return out.stdout.strip()
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None


def git_dirty(repo: Path) -> bool:
    try:
        out = subprocess.run(
            ["git", "-C", str(repo), "status", "--porcelain"],
            capture_output=True, text=True, check=True,
        )
        return bool(out.stdout.strip())
    except (subprocess.CalledProcessError, FileNotFoundError):
        return False


SYNCED_FROM_HEADER = """\
# SYNCED-FROM — export provenance, written by scripts/sync-from-claude.py.
# Do not hand-edit; regenerated on every sync run.
#
# WHAT IS DELIBERATELY NOT HERE: the source revision this export was built from.
# The source repo is private, so its commit id is not resolvable by anyone
# reading this repo — it is not provenance you can act on, it is only a
# permanent token correlating this repo to a private history, republished on
# every sync. The source revision IS recorded, in an operator-side ledger held
# with the (private-tier) export manifest outside this repo, joined to this file
# by exported_at. See scripts/README.md.
#
# Fields here are a closed allowlist enforced by the pre-push scan
# (check_provenance_stamp in scripts/sync_scan.py): adding any other key
# to this file blocks the push.
"""


def write_provenance_stamp(harness_dir: Path, source_dir: Path, private_commit_arg: str | None) -> dict:
    """Write the public harness/SYNCED-FROM, BEFORE the scans so they see the published bytes.

    Returns the private ledger record for append_provenance_ledger(); nothing in
    it beyond the export date and pipeline version ever reaches the repo.
    """
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if private_commit_arg:
        sha = private_commit_arg
        authoritative = True
        source_note = "source-repo (pushed) commit SHA, supplied via --private-commit"
    else:
        sha = git_head(source_dir) or "UNKNOWN"
        authoritative = False
        source_note = (
            "LOCAL source-repo git HEAD (no --private-commit given) — FALLBACK stamp; "
            "the 'no unpushed source changes' enforcement happens at push time, not here"
        )

    content = SYNCED_FROM_HEADER + f"exported_at: {now}\npipeline_version: {PIPELINE_VERSION}\n"
    (harness_dir / "SYNCED-FROM").write_text(content, encoding="utf-8")
    return {
        "exported_at": now,                       # join key to harness/SYNCED-FROM
        "pipeline_version": PIPELINE_VERSION,
        "source_revision": sha,
        "source_revision_is_pushed": authoritative,
        "source_note": source_note,
        "source_worktree_dirty_at_export": git_dirty(source_dir),
        "source_dir": str(source_dir),
        "exported_into": str(harness_dir.parent),
    }


def append_provenance_ledger(record: dict, manifest_path: Path) -> Path:
    """Record the private source revision. Call ONLY after every scan is green.

    Written beside the manifest because that is already the agreed private-tier
    home for data this repo must not carry, and because it keeps the mapping and
    the policy that produced it in one place.
    """
    ledger = manifest_path.resolve().parent / PROVENANCE_LEDGER_NAME
    if ledger.resolve().is_relative_to(record["exported_into"]):
        raise fatal(f"provenance ledger {ledger} resolves inside the export repo; refusing to write it")
    try:
        with open(ledger, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record) + "\n")
    except OSError as e:
        # Fail closed. An export whose source revision was never recorded
        # anywhere cannot answer "which revision produced this?" later, and
        # silently degrading to "no provenance at all" is how the private half
        # ends up back in the public file next time.
        raise fatal(
            f"could not append to the provenance ledger {ledger}: {e}. The public stamp "
            "carries no source revision by design, so this ledger is the ONLY record of "
            "which source revision produced this export — do not publish it without one."
        )
    return ledger


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    unrecorded: list[Path] = []  # a stamp written this run that has no ledger row yet
    # A plain SIGTERM skips `finally`. shortcut: SIGKILL still does; needs a ledger-row check at pre-push.
    previous = signal.signal(signal.SIGTERM, lambda signum, _frame: sys.exit(128 + signum))
    try:
        return _run(argv, unrecorded)
    finally:
        signal.signal(signal.SIGTERM, previous)
        # Any failed or unrecorded export must stay red under --scan-only / pre-push.
        for stamp in filter(Path.is_file, unrecorded):
            with open(stamp, "a", encoding="utf-8") as fh:
                fh.write("unrecorded_export: no ledger row, re-run the full sync\n")


def _run(argv: list[str] | None, unrecorded: list[Path]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--manifest", required=True, help="path to the REAL manifest.json (must be OUTSIDE repo-dir)")
    ap.add_argument(
        "--source", "--claude-home", dest="source", default=None,
        help="REQUIRED for a sync: the PRIVATE SOURCE REPO worktree to export from, "
             "e.g. ~/path/to/your-private-harness. No default — one would have to name "
             "a real private layout. --claude-home is a deprecated alias kept for older "
             "runbooks; the deploy target ~/.claude is NOT the export source "
             "(see module docstring).",
    )
    ap.add_argument("--repo-dir", default=str(Path(__file__).resolve().parents[1]), help="Gearbox repo root (default: parent of scripts/)")
    ap.add_argument("--private-commit", default=None, help="pushed private-repo commit SHA for the SYNCED-FROM stamp")
    ap.add_argument("--allow-missing-scanner", action="store_true", help="don't hard-fail if neither gitleaks nor semgrep is installed (local iteration only)")
    ap.add_argument("--scan-only", action="store_true", help="skip copy/scrub/provenance; just run both scan layers over repo-dir")
    ap.add_argument(
        "--push-remote", default=None,
        help="name of the remote being pushed to (pre-push hook argv[1]). Used to scope "
             "the outgoing-range exclusion to THAT remote's tracking refs; without it a "
             "new branch is scanned in full rather than narrowed.",
    )
    ap.add_argument(
        "--scan-push-input", action="store_true",
        help="read pre-push ref tuples from stdin and ALSO scan the exact objects the "
             "push would create (new commits' messages + author/committer identity, and "
             "every blob new in the range). The working tree is not what a push publishes.",
    )
    ap.add_argument("--scan-status-out", default=None, help="path to write machine-checkable scan-status.json")
    ap.add_argument("--scan-report-out", default=None, help="path to write the human-readable scan-report.txt")
    args = ap.parse_args(argv)

    repo_dir = Path(args.repo_dir).resolve()
    source_dir = Path(args.source).expanduser().resolve() if args.source else Path(".")
    manifest_path = Path(args.manifest).expanduser()

    try:
        manifest = load_manifest(manifest_path, repo_dir)
    except SyncError as e:
        print(f"FATAL: {e}", file=sys.stderr)
        return 2

    copied: list[str] = []
    provenance: dict | None = None
    ledger_path: Path | None = None

    if not args.scan_only:
        if args.source is None:
            print("FATAL: --source is required for a sync (only --scan-only may omit it). "
                  "Point it at your private source-repo worktree, e.g. "
                  "--source ~/path/to/your-private-harness", file=sys.stderr)
            return 2
        if not source_dir.is_dir():
            print(f"FATAL: --source not found: {source_dir}", file=sys.stderr)
            return 2
        harness_dir = repo_dir / "harness"
        harness_dir.mkdir(parents=True, exist_ok=True)
        unrecorded.append(harness_dir / "SYNCED-FROM")  # armed before the first copy
        try:
            scrub_rules = compile_scrub_rules(manifest)
            copied = copy_entries(manifest, source_dir, harness_dir, scrub_rules)
        except SyncError as e:
            print(f"FATAL: {e}", file=sys.stderr)
            return 2
        try:
            pruned = prune_settings_hooks(harness_dir, settings_hook_exclude(manifest))
        except SyncError as e:
            print(f"FATAL: {e}", file=sys.stderr)
            return 2
        for entry in pruned:
            print(f"DROPPED settings.json hook: {entry}", file=sys.stderr)
        try:
            for rel in mirror_public_files(repo_dir, harness_dir):
                print(f"MIRRORED public file into harness/: {rel}", file=sys.stderr)
        except SyncError as e:
            print(f"FATAL: {e}", file=sys.stderr)
            return 2
        scrub_tree(harness_dir, scrub_rules)
        provenance = write_provenance_stamp(harness_dir, source_dir, args.private_commit)
        print(f"== synced {len(copied)} entries into {harness_dir} ==")
        print(f"   harness/SYNCED-FROM stamps export date + pipeline_version {PIPELINE_VERSION} only")
        # docs/CATALOG.md is generated from harness/; a synced skill description makes it
        # stale and CI's test_catalog_is_current fails (v1.1.0, 2026-11-12). Rebuild it here.
        catalog = repo_dir / "scripts" / "build_catalog.py"
        if catalog.exists():
            built = subprocess.run([sys.executable, str(catalog)], capture_output=True, text=True)
            if built.returncode != 0:
                print(f"FATAL: build_catalog.py failed: {built.stderr.strip()}", file=sys.stderr)
                return 2
            print(f"   {built.stdout.strip()}")

    # --- Scan layer 1: secrets, whole Gearbox tree ---
    secrets_green, scanner, scanner_ver, secrets_output, secret_findings = run_secret_scan(repo_dir, args.allow_missing_scanner)

    # --- Scan layer 2: blocked-pattern grep, whole Gearbox tree ---
    patterns_green, patterns_output, hit_count = run_blocked_pattern_scan(repo_dir, manifest["blocked_patterns"])

    # --- Scan layer 2b: the exact objects an in-flight push would create ---
    outgoing_green, outgoing_output, outgoing_hits = True, "not requested (--scan-push-input off)", 0
    if args.scan_push_input:
        ranges = parse_push_refs(sys.stdin.read())
        if not ranges:
            outgoing_output = "no non-deleting refs on stdin — nothing outgoing to scan"
        else:
            outgoing_green, outgoing_output, outgoing_hits = run_outgoing_object_scan(
                repo_dir, ranges, _compile_blocked(manifest["blocked_patterns"]),
                push_remote=args.push_remote,
            )

    tree_hash = git_head(repo_dir) or "UNKNOWN"
    overall_green = secrets_green and patterns_green and outgoing_green
    skipped = scanner.startswith("NONE")  # a skipped scan is not a pass
    verdict = "RED" if not overall_green else "INCOMPLETE" if skipped else "GREEN"

    if provenance and overall_green:
        if skipped:
            print("No provenance ledger row: the secret scan was skipped, so this export "
                  "is not publishable.", file=sys.stderr)
        else:
            try:
                ledger_path = append_provenance_ledger(provenance, manifest_path)
            except SyncError as e:
                print(f"FATAL: {e}", file=sys.stderr)
                return 2
            unrecorded.clear()
            # Console only — the SHA is deliberately absent from the exported tree.
            print(f"   source revision {provenance['source_revision']} "
                  f"(pushed: {provenance['source_revision_is_pushed']}) recorded in {ledger_path}")

    report_lines = [
        "=== sync-from-claude.py scan report ===",
        f"repo_dir: {repo_dir}",
        "scan_scope: WHOLE Gearbox working tree (git ls-files --cached --others --exclude-standard)",
        f"tree_commit_hash: {tree_hash}",
        "",
        f"--- Layer 1: secrets ({scanner} {scanner_ver}) ---",
        secrets_output.strip(),
        f"LAYER 1 STATUS: {'SKIPPED' if skipped else 'GREEN' if secrets_green else 'RED'}",
        "",
        "--- Layer 2: blocked-pattern grep + published-provenance shape ---",
        patterns_output.strip(),
        f"LAYER 2 STATUS: {'GREEN' if patterns_green else 'RED'} ({hit_count} hit(s))",
        "",
        "--- Layer 2b: outgoing git objects (commits, messages, identities, blobs) ---",
        outgoing_output.strip(),
        f"LAYER 2b STATUS: {'GREEN' if outgoing_green else 'RED'} ({outgoing_hits} hit(s))",
        "",
        f"OVERALL: {verdict}",
    ]
    report_text = "\n".join(report_lines) + "\n"
    print(report_text)

    if args.scan_report_out:
        Path(args.scan_report_out).write_text(report_text, encoding="utf-8")

    if args.scan_status_out:
        status = {
            "status": verdict.lower(),
            "blocked_pattern_hits": hit_count,
            "outgoing_object_hits": outgoing_hits,
            "outgoing_objects_scanned": args.scan_push_input,
            "secret_findings": secret_findings,
            "scanner": scanner,
            "scanner_version": scanner_ver,
            "scan_scope": "whole-gearbox-tree",
            "tree_or_commit_hash": tree_hash,
            "synced_entries": len(copied),
            # The source revision is NOT reported here: this file is a scan
            # artifact that gets copied into evidence directories and pasted
            # into reports. It records only WHERE the revision was recorded.
            "provenance_ledger": str(ledger_path) if ledger_path else None,
            "pipeline_version": PIPELINE_VERSION,
            "generated_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        Path(args.scan_status_out).write_text(json.dumps(status, indent=2) + "\n", encoding="utf-8")

    if not overall_green:
        print("FATAL: scan found hits — see report above. NEVER weaken the scan; fix the source "
              "(transforms/manifest) instead.", file=sys.stderr)
        if provenance:
            print("No provenance ledger row was written; re-run the full sync after the fix.",
                  file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

