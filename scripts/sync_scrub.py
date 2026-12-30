"""sync_scrub.py — what sync-from-claude.py rewrites on the way into harness/.

Manifest loading, manifest-driven scrub rules, the targeted per-file transforms (CLAUDE.md,
settings.json hooks, deploy.pathspec), and the public routing-policy mirror.
Like the CLI, this module carries the MECHANISM only: every confidential string
lives in the external manifest.
"""
from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path


class SyncError(Exception):
    """Structural failure — fail closed, exit 2."""


def fatal(msg: str) -> "SyncError":
    return SyncError(msg)


# Bumped whenever the manifest contract changes shape. load_manifest() refuses
# any manifest that does not declare exactly this — a stale or foreign policy
# must fail closed rather than scan with rules this script cannot interpret.
MANIFEST_SCHEMA_VERSION = "2"

# ---------------------------------------------------------------------------
# Manifest loading + external-location guard
# ---------------------------------------------------------------------------

def load_manifest(manifest_path: Path, repo_dir: Path) -> dict:
    repo_dir = repo_dir.resolve()
    resolved = manifest_path.resolve()
    try:
        resolved.relative_to(repo_dir)
        inside_repo = True
    except ValueError:
        inside_repo = False
    if inside_repo:
        raise fatal(
            f"REFUSED: manifest path {resolved} resolves INSIDE the Gearbox worktree "
            f"({repo_dir}). The real manifest holds the confidential values as data and "
            "must live OUTSIDE this repo — pass --manifest pointing at your private-tier "
            "copy instead. Only sync-from-claude.manifest.example.json (a fake "
            "placeholder) may live in Gearbox."
        )
    if not resolved.is_file():
        raise fatal(f"manifest not found: {resolved}")
    with open(resolved, encoding="utf-8") as f:
        data = json.load(f)
    # FAIL CLOSED ON AN EMPTY OR UNVERSIONED POLICY (s06-fix finding D).
    # Presence-only checks accepted {"entries": [], "blocked_patterns": []} —
    # which compiles to zero patterns, finds zero hits, and reports GREEN having
    # checked nothing. A gate that cannot distinguish "clean" from "no policy
    # loaded" is not a gate. This matters more now that the manifest is the SOLE
    # home of the confidential literals.
    for key in ("entries", "blocked_patterns"):
        if key not in data:
            raise fatal(f"manifest missing required key: {key}")
        if not isinstance(data[key], list) or not data[key]:
            raise fatal(
                f"manifest key {key!r} is empty or not a list. An empty policy would "
                "produce a GREEN scan having checked nothing — refusing. Point "
                "--manifest / GEARBOX_EXPORT_MANIFEST at your real private-tier manifest."
            )
    schema = data.get("_meta", {}).get("schema_version")
    if schema != MANIFEST_SCHEMA_VERSION:
        raise fatal(
            f"manifest _meta.schema_version is {schema!r}, expected "
            f"{MANIFEST_SCHEMA_VERSION!r}. A stale or foreign manifest must fail "
            "closed, never scan with a policy this script does not understand."
        )
    return data


# ---------------------------------------------------------------------------
# Scrub rules — LOADED FROM THE MANIFEST, never hardcoded in this file.
#
# Rule shape: {"find": str, "replace": str, "regex": bool?, "ignorecase": bool?,
#              "path": str?}.  `path` is relative to harness/ and scopes the
# rule to that one file; absent means tree-wide. Rules are applied IN LIST
# ORDER, so a per-file rule must be listed before any tree-wide rule that would
# otherwise mangle its match.
#
# Replacement is LITERAL (applied via a lambda), so a replacement string
# containing backslashes or \g<...> is never re-interpreted as a backreference.
# ---------------------------------------------------------------------------

ScrubRule = "tuple[re.Pattern, str, str | None]"


def compile_scrub_rules(manifest: dict) -> list:
    raw = manifest.get("scrub_rules")
    if not isinstance(raw, list) or not raw:
        raise fatal(
            "manifest has no non-empty scrub_rules[] — refusing to export. The scrub "
            "strings are private-tier data and live ONLY in the manifest; an export "
            "with no rules would copy the source through verbatim."
        )
    rules = []
    for i, r in enumerate(raw):
        if not isinstance(r, dict) or "find" not in r or "replace" not in r:
            raise fatal(f"scrub_rules[{i}] must be an object with 'find' and 'replace'")
        pattern = r["find"] if r.get("regex") else re.escape(r["find"])
        flags = re.IGNORECASE if r.get("ignorecase") else 0
        try:
            rx = re.compile(pattern, flags)
        except re.error as e:
            raise fatal(f"scrub_rules[{i}] 'find' is not a valid regex: {r['find']!r} ({e})")
        rules.append((rx, r["replace"], r.get("path")))
    return rules


def apply_scrub_rules(text: str, rules: list, rel_path: str | None = None) -> str:
    out = text
    match_paths = {rel_path} if rel_path is not None else set()
    if rel_path in _SCRUB_SCOPE_ALIASES:
        match_paths.add(_SCRUB_SCOPE_ALIASES[rel_path])
    for rx, repl, scope in rules:
        if scope is not None and scope not in match_paths:
            continue
        out = rx.sub(lambda _m, _r=repl: _r, out)
    return out


# ---------------------------------------------------------------------------
# Transform application: PER-FILE targeted transforms, keyed by relative path.
#
# The manifest's `transforms` field is free-text ("Replace L26 ... with ...").
# That prose isn't machine-parseable in general, so this script does NOT try
# to interpret arbitrary prose — it implements a hand-authored, targeted
# rewrite function for every specific scrub-then-publish entry the s05
# manifest actually lists, keyed by that entry's relative path. A manifest
# entry with verdict=scrub-then-publish and NO matching function here is a
# HARD FAILURE (fail-closed: an unhandled scrub instruction must never
# silently ship as a raw copy) unless it also carries a generic
# transform recognized by apply_generic_transforms (currently just the
# blanket personal-path scrub, which scrub_tree also applies tree-wide as a
# second pass).
# ---------------------------------------------------------------------------

# The ordered find/replace table that used to live here is now
# manifest["scrub_rules"] — see compile_scrub_rules(). Only transforms whose
# logic is STRUCTURAL (marker-delimited block replacement, JSON key
# allowlisting, placeholder stamping) remain in this file, because their code
# names no confidential value.


def _scrub_claude_md(text: str) -> str:
    # s06 finding SC-06 — THE ROUTING DIGEST IS REAL CALIBRATION DATA.
    # The source's CLAUDE.md carries a rendered digest of the PRIVATE
    # model-routing.yaml: concrete model generations, the measured effort
    # ladder, the dead/operator-elected rungs, the peer-lane model id. That is
    # exactly the private-tier calibration the standing export policy says
    # never publishes (only the hand-maintained, EXAMPLE-marked profiles under
    # claude/ do). Replace the whole block with a pointer to the public,
    # genericized SSOT rather than shipping a second, real one.
    begin_matches = re.findall(r"<!--\s*BEGIN ROUTING\b", text)
    end_matches = re.findall(r"<!--\s*END ROUTING\s*-->", text)
    if not begin_matches or len(begin_matches) != len(end_matches):
        # Fail closed: missing or unmatched BEGIN/END marker pair means a
        # private routing digest may be shipping unscrubbed.
        raise fatal(
            "CLAUDE.md scrub: unmatched or missing BEGIN/END ROUTING markers "
            f"(found {len(begin_matches)} BEGIN, {len(end_matches)} END) — the private routing "
            "digest may be shipping unscrubbed. Fix _scrub_claude_md before exporting."
        )

    block_re = r"^<!-- BEGIN ROUTING.*?-->\n.*?^<!-- END ROUTING -->\n?"
    stripped, count = re.subn(block_re, "", text, flags=re.M | re.S)
    if (
        count == 0
        or count != len(begin_matches)
        or re.search(r"<!--\s*(?:BEGIN|END) ROUTING\b", stripped)
    ):
        raise fatal(
            "CLAUDE.md scrub: malformed or stray BEGIN/END ROUTING markers — the private routing "
            "digest may be shipping unscrubbed. Fix _scrub_claude_md before exporting."
        )

    placeholder = (
        "<!-- BEGIN ROUTING -->\n"
        "## Task routing — classify before you start\n"
        "\n"
        "This deployment's rendered routing digest is **deliberately not exported** — it is\n"
        "measured, provider-specific calibration data, not harness code. Render your own\n"
        "from the genericized SSOT that ships with this repo:\n"
        "\n"
        "    python3 ~/.claude/claude/scripts/render-routing-digest.py --variant full\n"
        "\n"
        "Run it after this repo's `./install.sh` has installed the renderer under\n"
        "`~/.claude`. Authority: `~/.claude/claude/model-routing.yaml` (EXAMPLE profiles —\n"
        "re-verify the model lineup, effort semantics and prices against live provider docs,\n"
        "then recalibrate with `/routing-update` before relying on any row).\n"
        "<!-- END ROUTING -->\n"
    )
    out, _ = re.subn(block_re, placeholder, text, flags=re.M | re.S)
    return out


def _scrub_settings_json(text: str) -> str:
    """Rebuild settings.json from an ALLOWLIST of keys, never a regex scrub.

    Dropped keys are dropped whole, not rewritten: some of them hold
    credential-adjacent values, and a rewrite of an unanticipated shape is a
    silent partial. An allowlist fails closed on anything new.
    """
    data = json.loads(text)
    allowed_keys = {"hooks", "statusLine"}
    return json.dumps({k: v for k, v in data.items() if k in allowed_keys}, indent=2) + "\n"


def _scrub_prod_status_pinned_sh(text: str) -> str:
    # The real pin only matches the operator's UNSCRUBBED script, so publishing
    # it would mislead an adopter into verifying against a file they can't have.
    return re.sub(
        r'PINNED_SHA256="[0-9a-f]{64}"',
        'PINNED_SHA256="REPLACE_ME_recompute_for_your_own_scrubbed_prod-status.sh"',
        text,
    )


# ---------------------------------------------------------------------------
# deploy.pathspec — publish the POLICY SHAPE, never the deployment's own map.
#
# The pathspec has three sections and they are NOT the same disclosure:
#
#   [live-state] / [settings-churn-keys] are generic categories over surfaces
#   this harness and the Claude Code binary already document publicly — glob
#   classes, never instances. They ship as-is, which is what lets the exported
#   classifier actually classify a real deploy target instead of being a toy.
#
#   [mode-0600] is different in kind. It is a list of which files on a deploy
#   target hold credentials — an attack-surface map, per-deployment, and of no
#   use to anyone else. Publishing it teaches nothing that generic placeholders
#   do not, so the export replaces it with fictional names.
#
# The obvious objection to fictional names is that they ship a classifier that
# silently protects nothing, which is worse than the disclosure. That is why
# `scripts/gearbox` REFUSES to deploy while a REPLACE_ME_ entry remains: the
# failure is loud and at the exact moment it matters, not silent.
#
# Everything outside the section bodies is REGENERATED from the template below
# rather than filtered, so private prose in the source's comments (decision
# ids, incident notes) cannot ride along, now or after a future edit. Unknown
# sections are a hard failure: a section this function has not classified could
# be anything, and defaulting to "publish it" is how maps leak.
#
# NOTE this function names NO string it removes. Naming the credential
# filenames here in order to match them would republish them one directory up
# from the file being cleaned — s06-fix finding 1+2, the reason scrub strings
# live in the manifest at all. Whole-section replacement needs no match string.
# ---------------------------------------------------------------------------

# Order matters: this tuple is compared to the section order as parsed, so it
# must track deploy.pathspec's own layout. `codex-target`/`codex-render` were
# added upstream when the Codex skill port became a second deploy target, and
# this transform had never classified them — the sync refused every run until
# each was decided (2026-08-15).
#
# Both ship REAL, for the same reason [live-state] does. `skills/*/codex` is a
# repo-relative glob and says nothing about any machine. `~/.codex/skills` is
# the standard Codex install path — identical for every user, so it reveals no
# deployment detail; it is not the [mode-0600] case, where the list IS a map of
# which files on one operator's box hold credentials. Templating it would ship
# a deploy.pathspec that cannot classify a real Codex target out of the box,
# which is the exact failure the [live-state] note below warns against.
_DEPLOY_PATHSPEC_SECTIONS = (
    "live-state", "settings-churn-keys", "codex-target", "codex-render", "mode-0600",
)

_DEPLOY_PATHSPEC_TEMPLATE = """\
# deploy.pathspec — the ONE tracked definition of how `scripts/gearbox` classifies
# a dirty path in the deploy target (~/.claude). Read by scripts/gearbox-classify.py;
# every consumer (deploy, drift, harvest, the SessionStart hook, the weekly loop)
# goes through that classifier, so this file is the single source of the policy.
#
# THREE CLASSES, fail-closed. Anything this file does not explicitly name is
# HARNESS-CODE — the loud class that aborts a deploy. Adding a path to a list
# below is a deliberate act of saying "a machine writes this; do not alarm on it".
#
#   HARNESS-CODE  authored harness source. Dirt here in the deploy target is a
#                 hotfix that has not been carried back. It ABORTS `gearbox deploy`
#                 and is only committed by an explicit `gearbox harvest`.
#   LIVE-STATE    runtime output that can ONLY be produced in the deploy target
#                 (auto-memory, plan trees, routing eval output). Dirt here is
#                 ROUTINE — it never blocks a deploy and is auto-harvested with
#                 provenance.
#   MACHINE-CHURN a value the Claude Code binary itself rewrites in response to a
#                 UI action (/model, /effort, "allow always", /plugin, /statusline).
#                 Same treatment as LIVE-STATE: auto-harvested, never blocking.
#                 Expressed as JSON key paths, not file paths — see below.
#
# Syntax: `[section]` headers; one entry per line; `#` comments; blank lines ignored.
# Globs: `*` matches within one path segment, `**` matches across segments.
#
# WHAT THIS EXPORTED COPY CARRIES, AND WHAT IT DOES NOT:
# [live-state], [settings-churn-keys], [codex-target] and [codex-render] are
# generic categories — glob classes over this harness's own documented runtime
# surfaces, the Claude Code binary's own settings keys, and the standard Codex
# skills location, which is the same path for everyone. They ship real, so this
# file classifies a live deploy target out of the box.
# [mode-0600] does not ship real. That list is a map of which files on a deploy
# target hold credentials; it is per-deployment and it is nobody else's
# business, so the names below are FICTIONAL PLACEHOLDERS. `gearbox deploy`
# refuses to run while any REPLACE_ME_ entry remains — an un-edited list would
# chmod nothing and protect nothing silently, which is worse than no list.

# --- LIVE-STATE: machine-written runtime surface -----------------------------
[live-state]
{live_state}

# --- MACHINE-CHURN: settings.json keys the binary rewrites on a UI action ------
# Dotted JSON key paths, one per line; each is a key some UI action rewrites
# under you (a model switch, an effort switch, an "allow always" click, a theme
# or plugin toggle). A changed key is churn iff it, or one of its dotted
# ancestors, is listed here. Everything else in settings.json — notably `hooks`,
# `env`, `permissions.deny`, `permissions.ask` and `permissions.defaultMode` —
# is HARNESS-CODE: a change there is real drift and MUST abort a deploy.
#
# Treating the whole file as harness source instead makes an ordinary model
# switch a deploy-aborting event AND makes `git merge --ff-only` refuse, which
# is the failure this split exists to prevent.
[settings-churn-keys]
{churn_keys}

# --- SECOND DEPLOY TARGET: the rendered Codex skill ports ---------------------
# `gearbox deploy` renders skills/<name>/codex/ into the Codex skills directory
# as a path-scoped copy that never deletes anything it did not write. A hand
# edit to a rendered skill there is a hotfix exactly like one in the primary
# deploy target: `gearbox drift` names it and `gearbox deploy` refuses until
# `gearbox harvest` carries it back. Nothing else under the Codex directory is
# touched, or even read.
#
# Both ship real: the target is the standard Codex location, identical for
# every user, and the render pattern is repo-relative.
[codex-target]
{codex_target}

[codex-render]
{codex_render}

# --- mode-sensitive files: git does not preserve 0600, so deploy re-applies it --
# FICTIONAL PLACEHOLDERS — replace all of them before you deploy. The categories
# to think about on your own target: a tool/server config holding tokens, a
# machine-local settings override, and an auth/session cache. Files like these
# are untracked by design (see .gitignore's never-track set) and a missing one
# is skipped silently, which is exactly why `scripts/gearbox` hard-fails on a
# leftover REPLACE_ME_ rather than quietly chmod-ing nothing.
[mode-0600]
REPLACE_ME_service-config-holding-tokens.json
REPLACE_ME_machine-local-overrides.json
REPLACE_ME_auth-session-cache.json
"""


def _scrub_deploy_pathspec(text: str) -> str:
    sections: dict[str, list[str]] = {}
    current = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        line = re.split(r"\s+#", line, maxsplit=1)[0].strip()  # drop trailing comments
        if not line:
            continue
        if line.startswith("[") and line.endswith("]"):
            current = line[1:-1]
            sections.setdefault(current, [])
            continue
        if current is None:
            raise fatal(f"deploy.pathspec scrub: entry before any [section]: {line!r}")
        sections[current].append(line)

    if tuple(sections) != _DEPLOY_PATHSPEC_SECTIONS:
        raise fatal(
            f"deploy.pathspec scrub: sections are {tuple(sections)!r}, expected "
            f"{_DEPLOY_PATHSPEC_SECTIONS!r}. A section this transform has not classified "
            "would be published verbatim — decide deliberately whether it is a generic "
            "category (ship it) or a deployment map (template it), then update "
            "_scrub_deploy_pathspec."
        )
    return _DEPLOY_PATHSPEC_TEMPLATE.format(
        live_state="\n".join(sections["live-state"]),
        churn_keys="\n".join(sections["settings-churn-keys"]),
        codex_target="\n".join(sections["codex-target"]),
        codex_render="\n".join(sections["codex-render"]),
    )


# Keyed by path RELATIVE TO harness/ (i.e. same as the manifest's rel_path).
# Only STRUCTURAL transforms live here — every find/replace whose match string
# is itself a confidential value now lives in manifest["scrub_rules"].
TARGETED_TRANSFORMS: dict[str, Callable[[str], str]] = {
    "CLAUDE.md": _scrub_claude_md,
    "settings.json": _scrub_settings_json,
    "scripts/prod-status-pinned.sh": _scrub_prod_status_pinned_sh,
    "scripts/deploy.pathspec": _scrub_deploy_pathspec,
}

# Destination path renames applied during export. CLAUDE.md is exported as
# CLAUDE.md.template so Claude Code does not auto-load private deploy-target
# rules when reading inside public harness/.
DEST_RENAMES: dict[str, str] = {
    "CLAUDE.md": "CLAUDE.md.template",
}
_SCRUB_SCOPE_ALIASES: dict[str, str] = {dst: src for src, dst in DEST_RENAMES.items()}


# A hook command names a harness file as ~/.claude/<rel>, $HOME/.claude/<rel>
# or ${HOME}/.claude/<rel>; <rel> runs to the first shell delimiter or quote.
_HOOK_FILE_REF = re.compile(r"""(?:~|\$HOME|\$\{HOME\})/\.claude/([^\s"'`;|&<>()]+)""")
_UNSAFE_REF_CHARS = set("$*?[]{}\\")


def hook_file_refs(command) -> list[str] | None:
    """Harness-relative files a hook command names, or None when it cannot be parsed.

    FAIL CLOSED: every ".claude" in the command must be consumed by one anchored
    reference, and no reference may carry a shell expansion, glob or "..". Any
    other shape (a project-relative path, a variable-built path) returns None, and
    the caller drops the hook rather than guess whether its file ships.
    """
    if not isinstance(command, str):
        return None
    refs = _HOOK_FILE_REF.findall(command)
    if command.count(".claude") != len(refs):
        return None
    for ref in refs:
        if _UNSAFE_REF_CHARS & set(ref) or ".." in ref.split("/"):
            return None
    return refs


def _hook_drop_reason(hook, harness_dir: Path, exclude: frozenset = frozenset()) -> str | None:
    """Why this settings.json hook must not ship, or None when it may."""
    if not isinstance(hook, dict):
        return "malformed hook entry (not an object)"
    if hook.get("type") != "command" and "command" not in hook:
        return None  # prompt/agent-style hook: names no file
    refs = hook_file_refs(hook.get("command"))
    if refs is None:
        return "unparseable file reference"
    for ref in refs:
        if ref in exclude:
            return f"excluded by manifest settings_hook_exclude: {ref}"
        if not (harness_dir / ref).is_file():
            return f"names a file not in the export: {ref}"
    return None


def settings_hook_exclude(manifest: dict) -> frozenset:
    """Manifest key `settings_hook_exclude`: harness-relative paths whose hooks stay unwired."""
    raw = manifest.get("settings_hook_exclude", [])
    if not isinstance(raw, list) or not all(isinstance(x, str) for x in raw):
        raise fatal("manifest settings_hook_exclude must be a list of harness-relative path strings")
    return frozenset(raw)


def prune_settings_hooks(harness_dir: Path, exclude: frozenset = frozenset()) -> list[str]:
    """Keep a settings.json hook only when every file its command names ships.

    s06 finding SC-07, widened in REP-03. The source settings.json wires hooks by
    path, under hooks/, scripts/ or any other folder. A hook survives only when
    each file it names exists in the exported harness/ tree and is not listed in
    the manifest's `settings_hook_exclude`; an unparseable reference is dropped
    (fail closed). Empty matcher groups and empty events go too.

    Run AFTER the copy, so "does this export actually contain the script" is a
    fact read off disk rather than a hardcoded list that drifts every time a
    hook is added or reclassified.
    """
    settings = harness_dir / "settings.json"
    if not settings.is_file():
        return []
    data = json.loads(settings.read_text(encoding="utf-8"))
    hooks = data.get("hooks", {})
    if not isinstance(hooks, dict):
        raise fatal("settings.json 'hooks' is not an object — refusing to export it")
    dropped: list[str] = []
    for event in list(hooks):
        groups = hooks[event] if isinstance(hooks[event], list) else []
        kept_groups = []
        for group in groups:
            if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
                dropped.append(f"{event}: malformed matcher group")
                continue
            kept = []
            for hook in group["hooks"]:
                reason = _hook_drop_reason(hook, harness_dir, exclude)
                if reason is None:
                    kept.append(hook)
                else:
                    cmd = hook.get("command") if isinstance(hook, dict) else hook
                    dropped.append(f"{event}: {cmd} ({reason})")
            if kept:
                group["hooks"] = kept
                kept_groups.append(group)
        if kept_groups:
            hooks[event] = kept_groups
        else:
            del hooks[event]
    settings.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return dropped


def check_settings_hooks(repo_dir: Path) -> list[str]:
    """Scan check: every hook command in harness/settings.json names only files in harness/.

    Runs inside the blocked-pattern layer, so the pre-push hook enforces it too.
    """
    settings = repo_dir / "harness" / "settings.json"
    if not settings.is_file():
        return []
    try:
        data = json.loads(settings.read_text(encoding="utf-8"))
    except ValueError as e:
        return [f"harness/settings.json: not valid JSON ({e})"]
    hooks = data.get("hooks", {}) if isinstance(data, dict) else None
    if not isinstance(hooks, dict):
        return ["harness/settings.json: 'hooks' is not an object"]
    hits = []
    for event, groups in hooks.items():
        for group in groups if isinstance(groups, list) else [None]:
            entries = group.get("hooks") if isinstance(group, dict) else None
            if not isinstance(entries, list):
                hits.append(f"harness/settings.json: {event}: malformed matcher group")
                continue
            for hook in entries:
                reason = _hook_drop_reason(hook, repo_dir / "harness")
                if reason:
                    cmd = hook.get("command") if isinstance(hook, dict) else hook
                    hits.append(f"harness/settings.json: {event}: dangling hook {cmd!r} ({reason})")
    return hits


# Files the exported harness reads from its own root that this repo keeps under
# claude/. Plan-execute and routing-retro look for <config root>/model-routing.yaml
# beside the skill tree. The private SSOT is real calibration data and never ships
# (see _scrub_claude_md), so the harness gets the PUBLIC, hand-maintained policy.
HARNESS_LAYOUT_COPIES = (("claude/model-routing.yaml", "model-routing.yaml"),)

# The harness runs inside Claude Code and dispatches subagents by Task token
# (haiku / sonnet / opus / fable); plan-execute's escalation matches the policy's
# model ids against those tokens. The public policy names vendor ids for any
# tool to read, so the harness copy rewrites the Claude-Code-dispatched profiles
# to tokens. Z.ai runs through Claude Code's env remap (opus -> glm-N,
# sonnet -> glm-N-flash). Every other profile and the price tables keep vendor ids.
_TIER_LINE = re.compile(r"^(\s+)(cheap_fast|workhorse|frontier_reasoner|apex_model):(\s+)([\w.-]+)(.*)$")
_TOKEN_PROFILES = {"anthropic": 4, "zai": 3}   # tier lines expected per profile (fail closed)
_HARNESS_POLICY_NOTE = ("# HARNESS COPY of claude/model-routing.yaml, written by scripts/sync-from-claude.py:\n"
                        "# the anthropic and zai model ids are Claude Code Task tokens (haiku/sonnet/opus/fable),\n"
                        "# the names plan-execute dispatches by; the gemini profile is called `google`.\n"
                        "# Edit claude/model-routing.yaml, not this file.\n")


def _task_token(provider: str, model_id: str) -> str | None:
    if provider == "anthropic":
        return next((t for t in ("haiku", "sonnet", "opus", "fable") if t in model_id), None)
    if re.fullmatch(r"glm-\d+(\.\d+)*-flash", model_id):
        return "sonnet"
    if re.fullmatch(r"glm-\d+(\.\d+)*", model_id):
        return "opus"
    return None   # e.g. glm-5.3-flashx: no known Task-token slot, so the export stops


def to_task_tokens(text: str) -> str:
    """The harness copy of the policy: Anthropic and Z.ai tier ids as Task tokens."""
    out, provider, in_providers, done = [], None, False, {p: 0 for p in _TOKEN_PROFILES}
    for line in text.splitlines(keepends=True):
        if re.match(r"^\S", line):                   # a top-level key ends the providers block
            in_providers = line.startswith("providers:")
            provider = None
        elif in_providers and re.match(r"^  [\w-]+:\s*(#.*)?$", line):
            provider = line.split(":")[0].strip()
        m = _TIER_LINE.match(line)
        if m and provider in _TOKEN_PROFILES:
            token = _task_token(provider, m.group(4))
            if token is None:
                raise fatal(f"harness policy: no Task token for {provider} id {m.group(4)!r}")
            line = f"{m.group(1)}{m.group(2)}:{m.group(3)}{token}{m.group(5)}\n"
            done[provider] += 1
        out.append(line)
    if done != _TOKEN_PROFILES:
        raise fatal(f"harness policy: expected tier lines {_TOKEN_PROFILES}, rewrote {done}")
    return _HARNESS_POLICY_NOTE + "".join(out)


def to_agy_profile(text: str) -> str:
    """The harness copy of the Gemini profile, as plan-execute passes it to Antigravity's `agy`.

    The runner names that provider `google`. `agy` offers no Flash-Lite model and no `minimal`
    effort, so the cheap tier takes the workhorse's model and effort map.
    """
    m = re.search(r"\n  gemini:\n(?:(?:    [^\n]*)?\n)+", text)
    if m is None:
        raise fatal("harness policy: no gemini profile to write as google")
    block, n = re.subn(r"(\n +)cheap_fast:( +)[^\n]*(\n +workhorse: +([^\n]*))", r"\1cheap_fast:\2\4\3", m.group(0))
    if n != 2:
        raise fatal(f"harness policy: expected a model and an effort line for gemini cheap_fast, found {n}")
    return text[:m.start()] + block.replace("\n  gemini:\n", "\n  google:\n", 1) + text[m.end():]


def to_deployed_consumer_paths(text: str) -> str:
    """`consumers:` keys name repo-only claude/ paths; the harness tree is rooted one level in."""
    head, sep, block = text.partition("\nconsumers:\n")
    block = re.sub(r"^  claude/((?:skills|scripts)/[^\s:]*:)", r"  \1       ", block, flags=re.M)
    if re.search(r"^  claude/", block, re.M):
        raise fatal("harness policy: a consumers: path under claude/ has no deployed equivalent")
    return head + sep + block


def mirror_public_files(repo_dir: Path, harness_dir: Path) -> list[str]:
    """Copy each HARNESS_LAYOUT_COPIES source from the export repo into harness/."""
    out = []
    for src_rel, dst_rel in HARNESS_LAYOUT_COPIES:
        src = repo_dir / src_rel
        if not src.is_file():
            raise fatal(f"harness layout copy: {src_rel} is missing from the export repo")
        dst = harness_dir / dst_rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        text = to_agy_profile(to_task_tokens(src.read_text(encoding="utf-8")))
        dst.write_text(to_deployed_consumer_paths(text), encoding="utf-8")
        out.append(dst_rel)
    return out


def scrub_tree(dest: Path, rules: list) -> None:
    """Apply the manifest's scrub_rules to every text file just copied.

    Belt-and-suspenders on top of the per-entry `transforms` prose: entries can
    miss a literal occurrence the manifest author didn't anticipate, and this
    pass is also what catches a name landing in a NEWLY synced file. Binary
    files are skipped here (decode failure -> left untouched); the scan layers
    below still cover them.
    """
    for path in dest.rglob("*"):
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, ValueError):
            continue
        new_text = apply_scrub_rules(text, rules, str(path.relative_to(dest)))
        if new_text != text:
            path.chmod(path.stat().st_mode | 0o200)
            path.write_text(new_text, encoding="utf-8")
