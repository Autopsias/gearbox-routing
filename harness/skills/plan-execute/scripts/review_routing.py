"""Resolve a session's ordered review backends without granting egress."""

import os
import re
from pathlib import Path

import provider_lane
import review_context
import ssot_policy
import verifier_park

BACKENDS = {"openai": "codex", "anthropic": "claude", "google": "agy"}


def routes():
    text = provider_lane.routing_ssot_path().read_text(encoding="utf-8")
    # Older policy overrides can contain just the egress grants.
    if "review_routes:" not in text:
        text = (Path(__file__).resolve().parents[3] / "model-routing.yaml").read_text(encoding="utf-8")
    return ssot_policy.review_routes(text)


def choices(executors, pin):
    """Exclude every author of a merged tree, even on quota fallback."""
    if not executors <= (BACKENDS.keys() | {"zai"}):
        raise ValueError("unrecognized executor family")
    table = routes()
    executor = "openai" if "openai" in executors else min(executors)
    allowed = [family for family in table[executor] if family not in executors]
    if pin is not None:
        allowed = [family for family in allowed if pin in (family, BACKENDS[family])]
    if not allowed:
        raise ValueError(f"no permitted reviewer for {sorted(executors)} (pin={pin!r})")
    return allowed


def authors(args):
    if args.plan_dir and args.session:
        if args.session == review_context.LAND and (args.harness or (Path(args.plan_dir) / "manifest.json").exists()):
            import manifest_io
            try:
                sessions = manifest_io.all_session_ids(manifest_io.load_manifest(args.plan_dir))
            except manifest_io.ManifestError as exc:
                raise ValueError("cannot establish land authors") from exc
        else:
            sessions = [args.session]
        families = {review_context.executor_family(args.plan_dir, sid) for sid in sessions}
        if families - {None}:
            return families - {None}
    if args.harness:
        return {"openai" if args.harness == "codex" else "anthropic"}
    return set()


def resolve(args):
    executors = authors(args)
    pin = args.reviewer
    if executors:
        args.harness = "codex" if "openai" in executors else "claude"
        chain = choices(executors, pin)
    else:
        # Standalone invocations without a dispatch record have no known author.
        chain = [k for k, v in BACKENDS.items() if ("claude" if pin is None else pin) in (k, v)]
        if not chain:
            raise ValueError("unknown reviewer")
    # Preserve the two historical ledger namespaces across retries and provider changes.
    args.reviewer = "codex" if args.cross_family_alias else "claude"
    if not executors and pin:
        args.reviewer = BACKENDS[chain[0]]
    return [BACKENDS[family] for family in chain]


def stamp_openai(member, cwd):
    """The begin receipt is advisory. Verify reads the policy again."""
    try:
        family = choices({"openai"}, os.environ.get("PLAN_EXECUTE_REVIEWER"))[0]
    except (OSError, ValueError):
        member.update(verifier_family=None, verifier_mode="on_box_human")
        return
    member["verifier_family"] = family
    if family == "google":
        member["verifier_mode"] = "cross_family"
    else:
        member["verifier_mode"] = verifier_park.codex_verifier_mode(cwd)


class QuotaRefusal(Exception):
    """Only explicit provider errors may trigger a different reviewer."""


def check_quota(error):
    if re.search(r"quota (?:exceeded|exhausted)|rate.limit(?:ed| exceeded)|usage limit|"
                 r"hit your (?:weekly |session )?limit|insufficient_quota|\b429\b", str(error), re.I):
        raise QuotaRefusal
