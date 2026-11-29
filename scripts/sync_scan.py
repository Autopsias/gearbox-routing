"""sync_scan.py — the scan layers of sync-from-claude.py (also run by .githooks/pre-push).

Layer 1 secrets (gitleaks / semgrep, with the verified-bytecode guard), layer 2
blocked patterns plus the published-provenance and hook checks, and layer 2b the
outgoing git objects. NO PATH EXEMPTIONS: this file is scanned like any other.
"""
from __future__ import annotations

import base64
import binascii
import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.parse
from pathlib import Path

from sync_scrub import check_settings_hooks, fatal

# ---------------------------------------------------------------------------
# Published provenance stamp: the closed field allowlist
# ---------------------------------------------------------------------------

PROVENANCE_LEDGER_NAME = "gearbox-export-provenance.jsonl"

SYNCED_FROM_REL = "harness/SYNCED-FROM"

# THE PUBLISHED PROVENANCE STAMP IS A CLOSED SET OF FIELDS.
# Enforced as a key allowlist rather than as a "no SHA-shaped token" regex: the
# thing being kept out is not one string, it is the whole class of private-tier
# facts about the source repo (its revision, its worktree state, its layout). An
# allowlist fails closed on a field nobody anticipated; a denylist only ever
# catches the one that was removed last time.
SYNCED_FROM_KEY_SHAPES = {
    "exported_at": re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$"),
    "pipeline_version": re.compile(r"^[0-9]+(?:\.[0-9]+)*$"),
}

def check_provenance_stamp(repo_dir: Path) -> list[str]:
    """Scan check: harness/SYNCED-FROM may carry ONLY the allowlisted fields.

    Runs inside the blocked-pattern layer, so the pre-push hook enforces it too.
    Comments are free text; every other non-blank line must be `key: value` with
    key on the allowlist and value matching that key's published shape.
    """
    stamp = repo_dir / SYNCED_FROM_REL
    if not stamp.is_file():
        return []  # nothing exported yet — not this check's business
    return _stamp_hits(stamp.read_text(encoding="utf-8", errors="replace"), SYNCED_FROM_REL)


def _stamp_hits(text: str, label: str) -> list[str]:
    allowed = ", ".join(sorted(SYNCED_FROM_KEY_SHAPES))
    hits: list[str] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        key, sep, value = stripped.partition(":")
        key, value = key.strip(), value.strip()
        shape = SYNCED_FROM_KEY_SHAPES.get(key) if sep else None
        if shape is None:
            hits.append(
                f"{label}:{lineno}: field {key!r} is not on the published-provenance "
                f"allowlist ({allowed}) — source-repo revisions and worktree state belong in "
                f"the operator-side ledger ({PROVENANCE_LEDGER_NAME}), never in this repo: "
                f"{stripped[:200]}"
            )
        elif not shape.match(value):
            hits.append(
                f"{label}:{lineno}: {key} value {value!r} does not match its "
                f"published shape {shape.pattern!r}"
            )
    return hits


# ---------------------------------------------------------------------------
# Scan layer 1: secrets (gitleaks -> semgrep -> loud gap)
# ---------------------------------------------------------------------------

# Python constant-folds split fake tokens ("AKIA" + "...") into real-looking
# secrets inside bytecode. Gitleaks also skips binary .pyc in Git diffs, so Git
# paths are refused explicitly and only verified local cache files are exempted.
BYTECODE_PATHSPECS = ["*.pyc", "*__pycache__*"]


def _plain_pathspec_env() -> dict:
    """GIT_*_PATHSPECS would silently change what the globs above match."""
    return {k: v for k, v in os.environ.items()
            if not (k.startswith("GIT_") and k.endswith("_PATHSPECS"))}


def _raise(err: OSError) -> None:
    raise err


def verified_bytecode(repo_dir: Path) -> tuple[list[str], str | None]:
    """(repo-relative .pyc paths safe to exempt from the filesystem scan, error).
    Safe means: nothing bytecode-like is in the index, and every .pyc on disk is
    git-ignored AND inside __pycache__/. Any doubt returns an error (fail closed).
    """
    git = ["git", "-C", str(repo_dir)]
    listed = subprocess.run([*git, "ls-files", "--cached", "--", *BYTECODE_PATHSPECS],
                            capture_output=True, text=True, errors="replace",
                            env=_plain_pathspec_env())
    if listed.returncode != 0:
        return [], f"git ls-files failed (rc={listed.returncode}): {listed.stderr.strip()}"
    if listed.stdout.strip():
        return [], f"bytecode is tracked or staged in Git:\n{listed.stdout.strip()}"
    found: list[str] = []
    try:
        for root, dirs, files in os.walk(repo_dir, onerror=_raise):
            dirs[:] = [d for d in dirs if d != ".git"]
            found += [(Path(root) / f).relative_to(repo_dir).as_posix()
                      for f in files if f.endswith(".pyc")]
    except OSError as e:
        return [], f"cannot enumerate .pyc files: {e}"
    for rel in found:
        rc = subprocess.run([*git, "check-ignore", "--quiet", "--", rel], capture_output=True,
                            env=_plain_pathspec_env()).returncode
        if rc not in (0, 1):
            return [], f"git check-ignore failed (rc={rc}) for {rel}"
        if rc == 1:
            return [], f"untracked .pyc is NOT git-ignored: {rel}"
        if "__pycache__" not in rel.split("/")[:-1]:
            return [], f".pyc outside __pycache__/: {rel}"
    return found, None


def run_secret_scan(repo_dir: Path, allow_missing: bool) -> tuple[bool, str, str, str, int]:
    """Returns (is_green, scanner_name, scanner_version, output_text, finding_count)."""
    bytecode, error = verified_bytecode(repo_dir)
    if error:
        return False, "bytecode-guard", "n/a", f"secret scan BLOCKED (fail-closed): {error}\n", -1
    gitleaks = shutil.which("gitleaks")
    if gitleaks:
        ver = subprocess.run([gitleaks, "version"], capture_output=True, text=True).stdout.strip()
        # NOTE: run with cwd=repo_dir and --source "." (relative), NOT an
        # absolute --source path. gitleaks's [rules.allowlist].paths regexes
        # (e.g. '^\.gitleaks\.toml$') match against the path AS REPORTED,
        # which is repo-relative only when --source is relative + cwd is the
        # repo root; an absolute --source makes every reported File: an
        # absolute path and silently defeats the allowlist (verified: the
        # committed .gitleaks.toml's own allowlist stopped matching its own
        # entries under an absolute --source).
        config_rel = ".gitleaks.toml"
        report_path = repo_dir / ".gitleaks-report.json"
        cmd = [
            gitleaks, "detect",
            "--source", ".",
            "--config", config_rel,
            "--no-git",  # scan working tree files as they sit, not just git-tracked diffs
            "--report-format", "json",
            "--report-path", str(report_path),
            "--redact",
            "-v",
        ]
        # errors="replace", not the default strict decode (2026-08-15): gitleaks
        # echoes a snippet of every match, so one non-UTF-8 byte anywhere in the
        # scanned tree raised UnicodeDecodeError HERE and took the whole run
        # down mid-scan — the loudest possible way to learn nothing. A scanner
        # that cannot report is worse than a scanner that reports mojibake.
        with tempfile.TemporaryDirectory() as tmp:
            if bytecode:
                # Ephemeral overlay: .gitleaks.toml stays untouched; only the
                # exact paths verified above are exempt.
                overlay = Path(tmp) / "overlay.toml"
                # ensure_ascii=False: TOML rejects JSON's surrogate-pair escapes.
                paths = ", ".join(json.dumps(f"^{re.escape(p)}$", ensure_ascii=False) for p in bytecode)
                overlay.write_text(
                    f"[extend]\npath = {json.dumps(config_rel)}\n\n"
                    f"[[allowlists]]\ndescription = \"verified ignored bytecode\"\npaths = [{paths}]\n",
                    encoding="utf-8",
                )
                cmd[cmd.index(config_rel)] = str(overlay)
            proc = subprocess.run(cmd, capture_output=True, text=True,
                                  errors="replace", cwd=str(repo_dir))
        output = proc.stdout + proc.stderr
        # gitleaks --no-git scans the filesystem tree directly, which WOULD include
        # dotfiles/hidden files (no shell-glob dotfile exclusion applied) — this is the
        # documented workaround for gitleaks#1927 (default git-log mode can miss
        # untracked/staged-only dotfiles); --no-git walks the raw filesystem instead.
        finding_count = 0
        if report_path.is_file():
            try:
                findings = json.loads(report_path.read_text(encoding="utf-8") or "[]")
                finding_count = len(findings) if isinstance(findings, list) else 0
            except (json.JSONDecodeError, ValueError):
                finding_count = -1  # report unparsable -> treat as unknown, never as 0/green
            finally:
                report_path.unlink(missing_ok=True)
        is_green = proc.returncode == 0 and finding_count == 0
        return is_green, "gitleaks", ver, output, finding_count
    semgrep = shutil.which("semgrep")
    if semgrep:
        report_path = repo_dir / ".semgrep-secrets-report.json"
        cmd = [semgrep, "--config", "p/secrets", "--json", "--output", str(report_path), "--quiet", str(repo_dir)]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        ver = subprocess.run([semgrep, "--version"], capture_output=True, text=True).stdout.strip()
        output = proc.stdout + proc.stderr
        finding_count = 0
        if report_path.is_file():
            try:
                data = json.loads(report_path.read_text(encoding="utf-8") or "{}")
                finding_count = len(data.get("results", []))
            except (json.JSONDecodeError, ValueError):
                finding_count = -1
            finally:
                report_path.unlink(missing_ok=True)
        is_green = proc.returncode == 0 and finding_count == 0
        return is_green, "semgrep-secrets(fallback)", ver, output, finding_count
    gap_msg = (
        "**** NO SECRET SCANNER INSTALLED **** neither gitleaks nor semgrep found on PATH.\n"
        "This is a LOUD, DOCUMENTED GAP, not a silent skip. Install gitleaks "
        "(brew install gitleaks) or semgrep (brew install semgrep, or pipx install semgrep).\n"
    )
    if allow_missing:
        return True, "NONE(allow-missing-scanner)", "n/a", gap_msg + "Proceeding anyway per --allow-missing-scanner (local iteration only).\n", 0
    return False, "NONE", "n/a", gap_msg, -1


# ---------------------------------------------------------------------------
# Scan layer 2: blocked-pattern grep, whole tree, git-ls-files-scoped
# ---------------------------------------------------------------------------

def tracked_and_untracked_files(repo_dir: Path) -> list[Path]:
    """Every file git would consider part of the tree: tracked + untracked-but-
    not-ignored. Deliberately whole-repo scope (adv-codex-scan-whole-repo) —
    not just harness/.
    """
    out = subprocess.run(
        ["git", "-C", str(repo_dir), "ls-files", "--cached", "--others", "--exclude-standard"],
        capture_output=True, text=True, check=True,
    )
    return [repo_dir / p for p in out.stdout.splitlines() if p.strip()]


# NO EXEMPTIONS. There used to be one — this very file was skipped by name, on
# the reasoning that a scrub rule legitimately contains the strings it matches.
# That reasoning was the defect: it made the single file holding every
# confidential literal the one file no gate could see (s06-fix finding 2). The
# literals now live in the external manifest instead, so the scan covers 100%
# of the tree and this set is deliberately gone. Do not reintroduce it.


def _decode_variants(raw: bytes) -> list[str]:
    """Every text rendering of a file the identifier scan must search.

    A blocked identifier only has to survive ONE encoding to get published, so
    a scan that looks at exactly one rendering is a scan with holes (s06-fix
    finding F). Returns the plain decode plus normalizations that fold known
    alternate spellings of the same identifier back onto the literal:
      * UTF-16 / latin-1 fallbacks for non-UTF-8 fixtures,
      * percent-decoding (`%2FUsers%2Fname`),
      * base64 decoding of any long base64-ish run,
      * the Claude project-key form `-Users-<user>-Dev-<Project>` -> slashes.
    """
    out: list[str] = []
    for enc in ("utf-8", "utf-16", "latin-1"):
        try:
            text = raw.decode(enc)
        except (UnicodeDecodeError, UnicodeError, ValueError):
            continue
        out.append(text)
        break  # first successful decode is the file's real text
    if not out:
        return []
    text = out[0]
    variants = [text]
    out = variants  # index 0 stays the file's real text, so line numbers are real
    out.append(urllib.parse.unquote(text))
    # Project-key form: Claude Code writes an absolute path as a dash-joined
    # directory name, which no slash-anchored pattern can match. Fold ONLY that
    # shape back to slashes — a blanket "-" -> "/" would corrupt ordinary
    # hyphenated words and manufacture false hits.
    out.append(re.sub(
        r"-Users-[A-Za-z0-9._-]+",
        lambda m: "/" + m.group(0).strip("-").replace("-", "/"),
        text,
    ))
    for chunk in re.findall(r"[A-Za-z0-9+/]{16,}={0,2}", text):
        try:
            decoded = base64.b64decode(chunk, validate=True).decode("utf-8", errors="ignore")
        except (ValueError, binascii.Error):
            continue
        if decoded.strip():
            out.append(decoded)
    # A normalization that changed nothing is not a second place to look — drop
    # it so one leak reports once, at its real line number.
    return list(dict.fromkeys(out))


def _compile_blocked(blocked_patterns: list[str]) -> list:
    compiled = []
    for pat in blocked_patterns:
        try:
            compiled.append((pat, re.compile(pat, re.IGNORECASE)))
        except re.error as e:
            raise fatal(f"manifest blocked_pattern is not a valid regex: {pat!r} ({e})")
    return compiled


def _match_all(label: str, raw: bytes, compiled: list, kind: str = "blocked_pattern") -> list[str]:
    found = []
    for variant_no, text in enumerate(_decode_variants(raw)):
        for lineno, line in enumerate(text.splitlines(), start=1):
            for pat, rx in compiled:
                if rx.search(line):
                    where = f"{label}:{lineno}" if variant_no == 0 else f"{label} (decoded form #{variant_no})"
                    found.append(f"{where}: matched {kind} {pat!r}: {line.strip()[:200]}")
    return found


# ---------------------------------------------------------------------------
# Repo-local commit-message policy — INDEPENDENT of the manifest.
#
# The surrounding environment's commit convention appends provenance trailers
# (a session URL and a co-author line) to every commit. On a private repo that
# is useful. On THIS repo it is a per-commit disclosure of a private session
# identifier and of which model wrote the change, published forever — it is why
# an earlier outgoing range had to be rebuilt. A convention that lives outside
# this repo cannot be relied on to make an exception for it, so the exception is
# enforced here, structurally, in both directions:
#
#   .githooks/commit-msg  refuses to CREATE such a commit.
#   .githooks/pre-push    (via this list, layer 2b) refuses to PUSH one, so a
#                         commit made with hooks disabled still cannot escape.
#
# These patterns are hardcoded, not manifest-driven: they are generic trailer
# key names, not confidential values, and the gate must work on any clone.
# The URL pattern is written escaped so this file does not itself contain the
# literal string an identifier sweep looks for.
# ---------------------------------------------------------------------------

FORBIDDEN_COMMIT_TRAILERS = [
    r"^\s*Claude-Session\s*:",
    r"^\s*Co-Authored-By\s*:",
    r"claude\.ai/code",
]
_FORBIDDEN_TRAILER_RX = [(p, re.compile(p, re.IGNORECASE)) for p in FORBIDDEN_COMMIT_TRAILERS]


# ---------------------------------------------------------------------------
# Scan layer 2b: THE OBJECTS ACTUALLY BEING PUSHED (s06-fix finding C)
#
# The working tree is not the thing a push publishes. A pre-push gate that
# scans `git ls-files` validates the CHECKOUT: an identifier in an EARLIER
# outgoing commit, in a commit MESSAGE, or in content since replaced by a clean
# uncommitted edit all sail through green. This scans the exact object set the
# push would create — every new commit's message and author/committer identity,
# and every blob reachable from the new commits but not from the remote.
# ---------------------------------------------------------------------------

def _git_out(repo_dir: Path, args: list[str]) -> str:
    return subprocess.run(
        ["git", "-C", str(repo_dir), *args], capture_output=True, text=True, check=True,
        env=_plain_pathspec_env(),
    ).stdout


def parse_push_refs(stdin_text: str) -> list[tuple[str, str | None]]:
    """pre-push stdin is `<local_ref> <local_oid> <remote_ref> <remote_oid>`."""
    ranges = []
    for line in stdin_text.splitlines():
        parts = line.split()
        if len(parts) != 4:
            continue
        _local_ref, local_oid, _remote_ref, remote_oid = parts
        if set(local_oid) == {"0"}:
            continue  # branch deletion — publishes nothing
        ranges.append((local_oid, None if set(remote_oid) == {"0"} else remote_oid))
    return ranges


def run_outgoing_object_scan(
    repo_dir: Path, ranges: list, compiled: list, push_remote: str | None = None
) -> tuple[bool, str, int]:
    hits: list[str] = []
    scanned_commits = 0
    scanned_blobs = 0
    for local_oid, remote_oid in ranges:
        # A known remote tip bounds the range exactly. For a brand-new branch,
        # fall back to "not already on THE DESTINATION REMOTE" — scoped to that
        # remote by name, never a bare `--remotes`. A bare `--remotes` excludes
        # anything present on ANY remote, so a branch already fetched from some
        # other remote (a local mirror, a fork, a backup clone) is treated as
        # already-published and scanned as empty. That is exactly backwards: what
        # matters is whether THIS remote has it.
        if remote_oid:
            excl = ["--not", remote_oid]
        elif push_remote:
            excl = ["--not", f"--remotes={push_remote}"]
        else:
            # No destination known — scan the whole branch. Expensive and
            # deliberately so: unknown destination must not narrow the scan.
            excl = []

        # (a) commit messages + author/committer identity fields.
        # The record separator is emitted by GIT (`%x00`), never passed through
        # argv — an argv string cannot contain a NUL byte, and building the
        # separator on this side raises ValueError: embedded null byte.
        sep = "\x00"
        log = _git_out(repo_dir, [
            "log", "--format=%x00%H%n%an <%ae>%n%cn <%ce>%n%s%n%b", local_oid, *excl,
        ])
        for chunk in log.split(sep):
            if not chunk.strip():
                continue
            scanned_commits += 1
            sha = chunk.strip().splitlines()[0][:12]
            label = f"commit {sha} (message/identity)"
            raw_chunk = chunk.encode("utf-8")
            hits += _match_all(label, raw_chunk, compiled)
            # Repo-local trailer policy — manifest-independent, see
            # FORBIDDEN_COMMIT_TRAILERS. Commit messages only: the hook file and
            # the docs legitimately name these trailers, so blobs are exempt.
            hits += _match_all(label, raw_chunk, _FORBIDDEN_TRAILER_RX,
                               kind="forbidden commit trailer")

        # (a2) no outgoing commit may introduce bytecode, even one later removed
        # (hence --full-history) or one only a merge adds (-m).
        added = _git_out(repo_dir, [
            "log", "--format=", "--name-only", "--no-renames", "--diff-filter=d",
            "--root", "-m", "--full-history", local_oid, *excl, "--", *BYTECODE_PATHSPECS,
        ])
        hits += [f"outgoing commit introduces bytecode: {p}" for p in added.splitlines() if p.strip()]

        # (b) every blob new in the range
        listing = _git_out(repo_dir, ["rev-list", "--objects", local_oid, *excl])
        oids = [ln.split(" ", 1)[0] for ln in listing.splitlines() if " " in ln]
        if not oids:
            continue
        types = subprocess.run(
            ["git", "-C", str(repo_dir), "cat-file", "--batch-check=%(objectname) %(objecttype)"],
            input="\n".join(oids) + "\n", capture_output=True, text=True,
        ).stdout
        paths = {ln.split(" ", 1)[0]: ln.split(" ", 1)[1] for ln in listing.splitlines() if " " in ln}
        for ln in types.splitlines():
            parts = ln.split()
            if len(parts) != 2 or parts[1] != "blob":
                continue
            oid = parts[0]
            raw = subprocess.run(
                ["git", "-C", str(repo_dir), "cat-file", "blob", oid], capture_output=True
            ).stdout
            scanned_blobs += 1
            hits += _match_all(f"outgoing blob {paths.get(oid, oid)}@{oid[:12]}", raw, compiled)
            if paths.get(oid) == SYNCED_FROM_REL:  # history publishes too, not only the checkout
                hits += _stamp_hits(raw.decode("utf-8", errors="replace"),
                                    f"outgoing {SYNCED_FROM_REL}@{oid[:12]}")

    hits = list(dict.fromkeys(hits))
    header = f"scanned {scanned_commits} outgoing commit(s), {scanned_blobs} new blob(s)"
    output = header + ("\n" + "\n".join(hits) if hits else " — no blocked-pattern hits")
    return (len(hits) == 0), output, len(hits)


def run_blocked_pattern_scan(repo_dir: Path, blocked_patterns: list[str]) -> tuple[bool, str, int]:
    """Manifest blocked patterns over the whole tree, PLUS the published-provenance
    shape check (check_provenance_stamp) — folded in here so it runs everywhere
    this layer runs, the pre-push hook included, with no second call site to forget.
    """
    files = tracked_and_untracked_files(repo_dir)
    compiled = _compile_blocked(blocked_patterns)
    hits: list[str] = []
    for f in files:
        if not f.is_file():
            continue
        rel = f.relative_to(repo_dir)
        try:
            raw = f.read_bytes()
        except OSError as e:
            # Fail closed: an unreadable TRACKED file is a gap in the gate, not
            # a file to wave through.
            hits.append(f"{rel}: UNREADABLE tracked file — cannot be cleared ({e})")
            continue
        hits += _match_all(str(rel), raw, compiled)
    hits += check_provenance_stamp(repo_dir)
    hits += check_settings_hooks(repo_dir)
    # Same identifier found in several decodings is one leak, not many.
    hits = list(dict.fromkeys(hits))
    output = (
        "\n".join(hits)
        if hits
        else "no blocked-pattern hits across whole Gearbox tree; published provenance stamp clean"
    )
    return (len(hits) == 0), output, len(hits)
