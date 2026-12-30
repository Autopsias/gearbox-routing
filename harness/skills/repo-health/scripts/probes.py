#!/usr/bin/env python3
"""The expensive probes — the ones a model runs and records with `health.py set`.

Every id here is emitted on EVERY run. A probe that does not apply says "na"
and names what was measured; it never disappears, because a scorecard that
silently shrinks reads healthier than the repo is.

Imports common + shape: health.py imports this, never the other way round.
"""
import os
import re
import sys
import tempfile
import uuid
from pathlib import Path

from accepted import audit_commands, cd_prefix, project_dir
from common import (check, loads, parse_json, pending_if_unread,
                    read_or_unread, run, typed, typed_items)
from quality_checks import complexity_command
from shape import MANIFEST_LOOKED_FOR
from vendor import vendored_dirs
from verify_journeys import VERIFY_SKILL, journeys_state, verify_proof

# Probes whose answer depends on the WORLD and not on this tree: a CVE feed, the
# latest versions on PyPI, an upstream repo that moved. health.py preserves a
# recorded probe result while the tree hash is unchanged, which is exactly right
# for the probes that READ the tree — identical code, still-true answer. It
# cannot bound these, and sec.vendor-pins is the sharpest case: it exists to
# notice that upstream moved, and upstream moving never changes a byte here, so
# keyed on the tree alone its pass would stand forever. So they expire instead.
#
# Declared HERE, beside the probes themselves, and not next to the preservation
# logic that consumes it: a set of ids maintained in the other file is exactly
# the kind of second list that drifts out of step with the first (which is the
# defect this whole module was split out to fix). test_health_shape.py asserts
# every id in here is really emitted, so a rename cannot silently unbind one.
WORLD_PROBES = {"sec.dep-vulns", "hyg.dep-freshness", "sec.vendor-pins",
                "sec.supply-chain"}
WORLD_PROBE_DAYS = 7

# A probe's `detail` is the command the agent is told to RUN — `fix-routes` puts
# it on the row and the PROBE prompt points straight at it. So the paths in it
# are resolved here, against this file, exactly as routes.py resolves the ones
# in its prompts: `<skill>` is a SKILL.md convention, and nothing downstream of
# SKILL.md can expand it. Same reason the deploy target is not used — a source
# checkout must probe the copy it is actually running.
SKILL_DIR = Path(__file__).resolve().parent.parent
_GEARBOX_ROOT = SKILL_DIR.parent.parent
if str(_GEARBOX_ROOT) not in sys.path:
    sys.path.insert(0, str(_GEARBOX_ROOT))

try:
    from lib.ontology.locator import locate_contract as _locate_contract  # noqa: E402
except ImportError:
    _locate_contract = None


def findings_path():
    """A scratch file for the supply-chain auditor's JSON — fresh on every run.

    `collect.py` writes it and `health_render.py` reads it back, so the two commands
    must name ONE path — and it must be a path nothing else can be holding.
    A single shared `/tmp/supply-chain.json` breaks both ways round: two health
    runs on different repos interleave and the second renders the FIRST repo's
    findings, and a file left behind by a collect that died renders as this
    run's result. Either way the verdict is wrong and nothing says so.

    Unique per CALL, not per import: one collect is one run. Deliberately not
    created here — `collect.py` creates it, so a render after a failed collect
    gets "no such file" instead of stale findings. ponytail: not cleaned up
    either; it is a scratch file in the OS temp dir, which is what that is for.
    """
    return Path(tempfile.gettempdir()) / f"repo-health-supply-chain-{uuid.uuid4().hex[:12]}.json"


def _pkg_test_script(repo, unread, tracked):
    """The string value of package.json's scripts.test, or "" if absent or invalid.

    A present-but-unparseable package.json (malformed JSON, empty file, or
    non-object root) is appended to `unread` so suite_probes keeps test.suite
    `pending` instead of reporting `na` ("no test suite detected").
    """
    raw = read_or_unread(repo, "package.json", unread, tracked)
    if not raw:
        present = os.path.lexists(repo / "package.json") or (
            tracked is not None and "package.json" in tracked
        )
        if present and "package.json" not in unread:
            unread.append("package.json")
        return ""
    try:
        data = loads(raw.lstrip("\ufeff"))
    except ValueError:
        unread.append("package.json")
        return ""
    if not isinstance(data, dict):
        unread.append("package.json")
        return ""
    scripts = data.get("scripts")
    val = scripts.get("test") if isinstance(scripts, dict) else None
    return val.strip() if isinstance(val, str) else ""


def suite_command(repo, shape, unread=None, tracked=None):
    """The command that runs the suite, or "". A present-but-unopenable
    Makefile/package.json is appended to `unread` (when given) instead of
    reading as "no suite" -- see common.read_or_unread; `tracked` is the
    repo's tracked-file list, which is half of what "present" means."""
    unread = [] if unread is None else unread
    if re.search(r"^test:", read_or_unread(repo, "Makefile", unread, tracked), re.M):
        return "make test"
    if _pkg_test_script(repo, unread, tracked):
        return "npm test"
    py_names = "\n".join(shape["py"])
    if shape["py"] and re.search(r"(^|/)(?:test_[^/]+\.py$|tests/)|_test\.py$", py_names, re.M):
        # scripts/pytest-m exists in the harness repo only; other repos get the plain command.
        return "scripts/pytest-m -q" if "scripts/pytest-m" in (tracked or ()) else "python3 -m pytest -q"
    return ""


# An optional "cd <folder> &&", then pytest, bare or under "uv run" with its options.
COLLECTS = re.compile(r"^(?:cd [\w./-]+ && )?"
                      r"(?:uv run(?: (?:--(?:extra|group|with|python|project|directory) [^\s-]\S*|-\S+))* )?"
                      r"(?:python3? -m pytest|pytest|scripts/pytest-m)\b")
# The optional queue wrapper of a recipe: $(if $(GOVRUN),"$(GOVRUN)" ... --)
GOVRUN_PART = re.compile(r"\$\(if \$\(GOVRUN\),(?:[^()]|\([^()]*\))*\)\s*")
# Anything that would run a second command beside the test.
SECOND_COMMAND = re.compile(r"[;&|<>`\\]|\$\(")


def collect_command(repo, suite, unread, tracked):
    """(collect command, "") or ("", why there is none) for the suite command.

    shortcut: only pytest recipes and jest scripts are recognised; any other
    recipe stays pending as 'no collect form' -- add a form here when one recurs.
    """
    if suite == "make test":
        m = re.search(r"^test:[^\n]*\n(?:[ \t]*\n)*\t[@+-]*([^\n]+)",
                      read_or_unread(repo, "Makefile", unread, tracked), re.M)
        first = GOVRUN_PART.sub("", m.group(1).strip() if m else "")
        head = COLLECTS.match(first)
        test_only = head and not SECOND_COMMAND.search(first[head.end():])
        return (first + " --collect-only -q", "") if test_only else ("", "no collect form")
    if suite == "npm test":
        script = _pkg_test_script(repo, unread, tracked)
        return ("npm test -- --listTests", "") if re.match(r"^jest(?:\s|$)", script) else ("", "no collect form")
    return suite + " --collect-only -q", ""


BLIND_SPOTS = re.compile(r"^#+\s*What this does not see\b", re.M | re.I)


def verify_check(repo, shape, suite, unread, tracked):
    """ai.verify-command: a suite command that cannot start is no verify loop,
    so a repo with a suite stays `pending` until the agent runs its collect form."""
    gate = shape["hooks"] or re.search(r"^(check|verify|lint):",
                                       read_or_unread(repo, "Makefile", unread, tracked), re.M)
    note = f"lint gate: {'hooks/make target' if gate else 'none found'}"
    title = "One-command verification loop"
    add_suite = "add a single `make check` (lint+types+tests) agents can run"
    skill, text, found = repo / VERIFY_SKILL, None, "none"
    try:
        if skill.is_file():
            text, found = skill.read_text(errors="replace"), "found"
    except OSError:
        found = "unreadable"
    sees = "found" if text is not None and BLIND_SPOTS.search(text) else "none"
    proof, journeys = verify_proof(repo, text), journeys_state(repo)
    facts = (f"verify skill: {found}; "
             f"'What this does not see' section: {sees}; proof: {proof}; journeys.json: {journeys}; ")
    missing = [m for m, ok in (("a readable verify skill (.claude/skills/verify/SKILL.md)", text is not None),
                               ("a 'What this does not see' section in it", sees == "found"),
                               ("a valid journeys.json", journeys != "invalid"),
                               ("a PROVEN receipt matching the current SKILL.md and journeys.json",
                                proof == "proven")) if not ok]
    fix = missing and ("add " + "; add ".join(missing) + "; prove it with: python3 scripts/replay_verify.py "
                       "--repo <repo> --fix <commit that fixed a real bug>")
    if not suite:
        return check("ai.verify-command", "ai_readiness", "advisory", title,
                     "warn" if gate else "fail", f"{facts}suite: none; {note}",
                     f"{add_suite}; {fix}" if fix else add_suite)
    cmd, why = collect_command(repo, suite, unread, tracked)
    if fix:
        return check("ai.verify-command", "ai_readiness", "advisory", title, "warn",
                     facts + (f"run: {cmd}" if cmd else why) + f" (suite: {suite}; {note})", fix)
    # Record: pass only on exit 0 AND >= 1 test collected; start failure -> fail with
    # the first error line; timeout -> stay pending. Detail keeps suite and gate.
    return check("ai.verify-command", "ai_readiness", "advisory", title, "pending",
                 facts + (f"run: {cmd}" if cmd else f"{why}; run the suite command by hand") +
                 f" (suite: {suite}; {note}) -- pass only if it exits 0 and collects 1+ test; "
                 "start failure -> fail with the first error line; timeout -> pending",
                 "" if gate else add_suite)


def probe(cid, layer, tier, title, why_not, cmd):
    """One expensive probe, ALWAYS emitted.

    A check that disappears when the repo shape says it does not apply is
    indistinguishable from a check that passed — and when the shape reading is
    wrong (requirements-ci.txt) the scorecard silently shrinks and
    reads healthier. So `why_not` is either empty (the probe applies: pending,
    with the command to run) or the measured reason it does not, in words that
    name what was looked for.
    """
    return check(cid, layer, tier, title, "na" if why_not else "pending",
                 why_not or cmd)


def diff_window(repo):
    """Why sec.diff-review does not apply to this repo, or "" when it does.

    `rc != 0` is git FAILING, not an empty window, and folding the two together
    made the check say "no commits in the last 30 days" about a repo it never
    read — a measured-sounding `na` over a question nobody answered.
    """
    rc, out = run(["git", "log", "--oneline", "-1", "--since=30.days"], repo)
    if rc != 0:
        # "" means the probe APPLIES, so the check stays `pending` with the
        # command on it. That is the honest answer to a git call that failed: we
        # do not know whether there is a diff, so nobody has looked yet. `na`
        # would have claimed "no commits in the last 30 days" — a measured
        # sentence about a repo git never answered for — and `na` is CLEAR, so
        # the check would also have left fix-routes entirely.
        return ""
    return "" if out else "no commits in the last 30 days — nothing to review"


def house_ratchet(repo):
    """(directory holding the house ratchet, why there is none — "" when there is).

    scripts/quality/ is where the ratchet lives in its source repo; tools/ is
    where vendor_quality.py puts the byte-identical copies in every ADOPTING
    repo. Looking in the first place only made every adopter read "no house
    ratchet".
    """
    for d in ("scripts/quality", "tools"):
        if (repo / d / "check_file_sizes.py").exists():
            return d, ""
    return "scripts/quality", ("no scripts/quality/check_file_sizes.py and no vendored "
                               "tools/check_file_sizes.py — this repo has no house ratchet")


def _summarize_validate_findings(data):
    findings = typed_items(data.get("findings"))
    sample = "; ".join(
        f"{f.get('path', '$')}: {f.get('message', f.get('code', 'invalid'))}"
        for f in findings[:3]
    )
    suffix = f" ({sample})" if sample else ""
    return f"validate: {len(findings)} schema error(s){suffix}"


def _summarize_contract_step(name, rc, out):
    """Return (failure_summary, metrics_dict) for one ontology_cli.py --json invocation."""
    data = parse_json(out)
    if rc == 0:
        if name == "certify":
            scn = typed(data.get("scenarios") if data else None, dict, {})
            return "", {"scenarios": int(scn.get("total", 0) or 0)}
        if name == "check-guarded":
            return "", {"guarded_files": int((data or {}).get("checked_files", 0) or 0)}
        return "", {}
    if data is None or data.get("error"):
        err = data["error"] if (data and data.get("error")) else (out.splitlines()[:1] or [f"exit {rc}"])[0]
        return f"{name} error: {err}", {}
    if name == "validate":
        return _summarize_validate_findings(data), {}
    if name == "scan":
        findings = typed_items(data.get("findings"))
        bw = sum(1 for f in findings if f.get("code") == "forbidden_bare_word")
        drift = len(findings) - bw
        parts = ([f"{drift} drift/enum"] if drift else []) + ([f"{bw} bare-word"] if bw else [])
        return f"scan: {', '.join(parts) or f'{len(findings)} finding(s)'}", {}
    if name == "certify":
        contradictions = len(typed_items(data.get("contradictions")))
        scn_fails = len(typed_items(typed(data.get("scenarios"), dict, {}).get("failures")))
        parts = ([f"{contradictions} policy contradiction(s)"] if contradictions else []) + (
            [f"{scn_fails} scenario failure(s)"] if scn_fails else [])
        return f"certify: {', '.join(parts) or 'certification failed'}", {}
    failures = typed_items(data.get("failures"))
    sample = ", ".join(str(f.get("path", "")) for f in failures[:3] if f.get("path"))
    suffix = f" ({sample})" if sample else ""
    return f"check-guarded: {len(failures)} guarded-file failure(s){suffix}", {}


def _cached_contract_advisory(title, loc, val_out, val_msg):
    """Return advisory `na` check for a cached draft contract (never inflates score)."""
    if not val_msg:
        try:
            raw = loc.path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            raw = ""
        cached = parse_json(raw, dict, None)
        if cached is not None:
            n_entities = len(typed(cached.get("entities"), dict, {}))
            n_enums = len(typed(cached.get("enums"), dict, {}))
            return check(
                "cq.domain-contract", "code_quality", "advisory", title, "na",
                f"no committed domain-contract.json (cached draft valid: {n_entities} entities, "
                f"{n_enums} enums — run /plan-harden or /spec-builder to certify)",
            )
    if val_msg and parse_json(val_out, dict, None) is None:
        return check(
            "cq.domain-contract", "code_quality", "advisory", title, "na",
            f"no committed domain-contract.json (cached draft validation could not run at {loc.path}: {val_msg})",
        )
    return check(
        "cq.domain-contract", "code_quality", "advisory", title, "na",
        f"no committed domain-contract.json (cached draft invalid at {loc.path} — delete the cache file to regenerate)",
    )


def _resolve_domain_contract(repo):
    """Resolve contract via lib.ontology.locator, with repo-only fallback for standalone copies."""
    if _locate_contract is not None:
        try:
            return _locate_contract(repo, allow_cache=True)
        except ValueError:
            return None
    for rel, src in (("domain-contract.json", "repo_root"), (".claude/domain-contract.json", "repo_claude")):
        cand = repo / rel
        if cand.is_file():
            return type("_Loc", (), {"path": cand.resolve(), "source": src})()
    return None


def domain_contract_check(repo):
    """cq.domain-contract: opt-in ontology validate, scan, certify, and check-guarded via Gearbox's CLI."""
    title = "Domain contract checks clean"
    loc = _resolve_domain_contract(repo)
    if loc is None:
        return check("cq.domain-contract", "code_quality", "advisory", title, "na",
                     "no domain-contract.json or .claude/domain-contract.json found")
    cli = SKILL_DIR.parent.parent / "scripts" / "ontology_cli.py"
    if not cli.is_file():
        return check("cq.domain-contract", "code_quality", "advisory", title, "pending",
                     f"ontology_cli.py not found at {cli}")
    repo_abs = str(repo.resolve())
    contract_abs = str(loc.path.resolve())
    py = sys.executable or "python3"
    val_rc, val_out = run([py, str(cli), "validate", "--contract", contract_abs, "--json"], repo_abs)
    val_msg, _ = _summarize_contract_step("validate", val_rc, val_out)
    if loc.source == "cache":
        return _cached_contract_advisory(title, loc, val_out, val_msg)
    if val_msg:
        return check("cq.domain-contract", "code_quality", "advisory", title, "fail",
                     val_msg,
                     "fix the reported domain-contract.json schema validation errors")
    steps = (
        ("scan", [py, str(cli), "scan", "--repo", repo_abs, "--contract", contract_abs, "--json"]),
        ("certify", [py, str(cli), "certify", "--contract", contract_abs, "--json"]),
        ("check-guarded", [py, str(cli), "check-guarded", "--repo", repo_abs, "--contract", contract_abs, "--json"]),
    )
    problems, metrics = [], {"scenarios": 0, "guarded_files": 0}
    for name, argv in steps:
        rc, out = run(argv, repo_abs)
        msg, extra = _summarize_contract_step(name, rc, out)
        if msg:
            problems.append(msg)
        metrics.update(extra)
    if problems:
        return check("cq.domain-contract", "code_quality", "advisory", title, "fail",
                     "; ".join(problems),
                     "fix the reported domain-contract drift, policy/scenario, or guarded-file failures")
    return check("cq.domain-contract", "code_quality", "advisory", title, "pass",
                 f"validate, scan, certify ({metrics['scenarios']} scenario(s)), and check-guarded "
                 f"({metrics['guarded_files']} file(s)) passed")


def suite_probes(repo, shape, files):
    """The ai.verify-command and test.* probes, which all hang off the suite command."""
    suite_unread = []
    suite = suite_command(repo, shape, suite_unread, files)
    no_suite = ("" if suite else "no test suite detected — looked for a `test:` target in "
                                 "Makefile, a \"test\" script in package.json, and "
                                 "test_*.py/*_test.py/tests/ among the tracked .py files")
    yield pending_if_unread(verify_check(repo, shape, suite, suite_unread, files), suite_unread, "verification loop")
    yield pending_if_unread(probe("test.suite", "tests", "blocking", "Test suite green", no_suite,
                f"run: {suite}"), suite_unread, "test-suite presence")
    yield pending_if_unread(probe("test.runtime", "tests", "advisory", "Suite runtime reasonable", no_suite,
                "record wall-clock seconds of the suite run "
                "(add --durations=15 to name the slow tests)"), suite_unread, "test-suite presence")
    yield pending_if_unread(probe("test.collection-cost", "tests", "advisory",
                "Collection is cheap", no_suite,
                "run: time pytest --collect-only -q  — collection is paid by EVERY "
                "invocation and by every parallel worker; warn over ~10 s or 15% of the run"), suite_unread, "test-suite presence")
    yield pending_if_unread(probe("test.parallel-safety", "tests", "advisory",
                "Suite is parallel-safe", no_suite,
                "only if xdist is installed: pytest -p randomly (order) and ~/.claude/scripts/govrun --max-wait 0 pytest -n 2 (background), "
                "twice each — both green twice => safe; else record na with the reason"), suite_unread, "test-suite presence")


def pending_checks(repo, shape, files=None):
    no_manifest = ("" if shape["manifests"]
                   else "no dependency manifest tracked — " + MANIFEST_LOOKED_FOR)
    no_py = "" if shape["py"] else "no first-party .py files tracked (outside the repo's own excludes)"
    # cq.lint and sec.sast are the two checks the catalog promises to a JS/TS repo
    # as well — eslint for the linter, and semgrep's p/default rules cover TS. Gated
    # on .py alone they read "na: no first-party .py files tracked" on a pure-TS
    # repo, which is the shrinking scorecard one layer down: a whole lint layer went
    # quiet on a repo with plenty to lint (observed). The ruff-only rule
    # sets below (C901, F401…) stay on no_py, because those really are Python-only.
    no_code = ("" if (shape["py"] or shape["js"]) else
               "no first-party .py/.ts/.js files tracked (outside the repo's own excludes)")
    lint_cmd = "run: " + " ; ".join((["ruff check ."] if shape["py"] else [])
                                    + (["npx eslint ."] if shape["js"] else [])
                                    or ["ruff check . / npx eslint . for this ecosystem"])
    sast_cmd = ("run: semgrep scan --config p/default"
                + (" --config p/python" if shape["py"] else "") + " --error"
                + (" (fallback: bandit -r <src> -ll)" if shape["py"] else "")
                + " — deep pass: security-scanner agent")
    no_window = diff_window(repo)
    # The DISK decides whether this install vendors anything, not the manifest.
    # Gating on vendor.json alone meant an install carrying third-party skill
    # trees with no manifest read `na — it vendors no skills`: the same empty
    # manifest that made vendor.py's own `verify` exit 0 (see vendor.load), one
    # layer up, where the operator actually reads it.
    no_vendor_json = ("" if (SKILL_DIR / "vendor.json").exists() or vendored_dirs()
                      else "this repo-health install has no vendor.json and no "
                           "vendor/ trees — it vendors no skills")
    ratchet_dir, no_ratchet = house_ratchet(repo)
    no_workflows = ("" if shape["workflows"]
                    else "no .github/workflows/*.yml — this repo runs no GitHub Actions")
    pdir = project_dir(shape["manifests"]) or "."
    where = cd_prefix(pdir)
    audit = audit_commands(repo, shape, pdir)

    yield check("sec.secrets-history", "security", "blocking",
                "No secrets in git history", "pending",
                "run: gitleaks git . --no-banner --redact  (older CLI: gitleaks detect --source .)")
    yield probe("sec.dep-vulns", "security", "blocking",
                "No known-vulnerable dependencies", no_manifest,
                "run: " + ("; ".join(audit) or "pip-audit / npm audit for this ecosystem"))
    yield probe("hyg.dep-unused", "hygiene", "advisory",
                "No unused/undeclared dependencies", no_manifest,
                "run: deptry .  (or: uvx deptry .)  — Python; knip for TS repos")
    yield probe("hyg.dep-freshness", "hygiene", "advisory",
                "Dependencies reasonably fresh", no_manifest,
                "run: pip list --outdated (count) / npm outdated — rot before it is a CVE")
    findings = findings_path()
    yield probe("sec.supply-chain", "security", "advisory",
                "Dependency tree free of supply-chain risk", no_manifest,
                f"run: Trail of Bits' supply-chain-risk-auditor (trailofbits/skills, not "
                f"vendored here; install it yourself): {where}python3 collect.py . --json {findings}  then "
                f"python3 render.py {findings} — covers the whole "
                "lockfile tree, abandoned upstreams, publisher concentration, "
                "install scripts")
    yield probe("sec.diff-review", "security", "advisory",
                "Recent changes security-reviewed", no_window,
                "dispatch scoped reviewer agents over the review window — SKILL.md "
                "'Reviewing the diff without the operator'. The built-in "
                "/security-review is operator-only and cannot be fired by an "
                "agent, which is why this probe used to sit pending forever. "
                "Record confirmed findings only, never raw agent output")
    yield probe("sec.sast", "security", "advisory", "Static analysis (SAST) clean",
                no_code, sast_cmd)
    yield probe("cq.lint", "code_quality", "advisory", "Linter clean", no_code, lint_cmd)
    yield probe("cq.complexity", "code_quality", "advisory", "Complexity in bounds", no_py,
                complexity_command(repo, ratchet_dir))
    yield probe("cq.slop", "code_quality", "advisory", "No agent-slop patterns", no_py,
                "run: ruff check --select F401,F841,E722,ERA001,BLE001 . (count)")
    yield probe("sec.vendor-pins", "security", "advisory",
                "Vendored skills at reviewed pins", no_vendor_json,
                f"run: python3 {SKILL_DIR}/scripts/vendor.py verify && python3 "
                f"{SKILL_DIR}/scripts/vendor.py check  "
                "(verify = local copy unedited; check = upstream moved. "
                "Applying an update is always a human decision)")
    yield probe("cq.ratchet", "code_quality", "advisory",
                "House quality ratchet green", no_ratchet,
                f"run: python3 {ratchet_dir}/check_file_sizes.py && "
                f"python3 {ratchet_dir}/check_function_lengths.py")
    yield domain_contract_check(repo)
    yield from suite_probes(repo, shape, files)
    yield probe("ci.wall-clock", "ci", "advisory", "CI wall-clock reasonable", no_workflows,
                "run: gh run list --limit 20 --json startedAt,updatedAt,conclusion,workflowName"
                " | python3 <skill>/scripts/health.py ci-median  (duration = updatedAt - startedAt)")


