#!/usr/bin/env python3
"""Validate a plan spec JSON file. Surfaces errors before build."""
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_plan
from build_plan import validate_spec

_SH_N_RE = re.compile(
    r"\b(?:ba|z|da|k)?sh\s+(?:-[A-Za-z]+\s+)*-[A-Za-z]*n[A-Za-z]*(?:\s+-[A-Za-z]+)*\s+([^;&|\n`]+)"
)
_SCRIPT_EXTS = (".sh", ".bash", ".zsh", ".ksh")


def _is_script_operand(token):
    clean = token.strip("\"',():;")
    if not clean or clean.startswith("-") or "<" in clean or ">" in clean:
        return False
    return "/" in clean or clean.startswith("$") or clean.endswith(_SCRIPT_EXTS)


def _find_multi_arg_sh_n(text):
    if not isinstance(text, str) or "-n" not in text:
        return None
    for match in _SH_N_RE.finditer(text):
        operands = []
        for raw_tok in match.group(1).split():
            if not _is_script_operand(raw_tok):
                break
            operands.append(raw_tok.strip("\"',():;"))
        if len(operands) >= 2:
            return match.group(0).strip()
    return None


def validate_shell_syntax_checks(spec):
    """Refuse multi-operand `bash -n <f1> <f2>` commands that silently skip <f2>."""
    for s in spec.get("sessions") or []:
        sid = s.get("id", "<unknown>")
        bad = _find_multi_arg_sh_n(s.get("prompt"))
        if bad:
            raise ValueError(
                f"session {sid} prompt runs multi-operand `{bad}` — bash/sh -n checks only the "
                "first script and treats extra files as $1; run once per script "
                "(e.g. `bash -n a.sh && bash -n b.sh`)"
            )
        checks = (s.get("verify") or {}).get("checks") or []
        for idx, chk in enumerate(checks):
            texts = [chk] if isinstance(chk, str) else list(chk.values()) if isinstance(chk, dict) else []
            for val in texts:
                bad = _find_multi_arg_sh_n(val)
                if bad:
                    raise ValueError(
                        f"session {sid} verify.checks[{idx}] runs multi-operand `{bad}` — "
                        "bash/sh -n checks only the first script; run once per script "
                        "(e.g. `bash -n a.sh && bash -n b.sh`)"
                    )


def main():
    if len(sys.argv) != 2:
        print("Usage: validate_spec.py <spec.json>", file=sys.stderr)
        sys.exit(1)
    spec_path = Path(sys.argv[1])
    try:
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
        validate_spec(spec)
        # Enforce the same read-only acceptance_review gate guard as build_plan.build().
        build_plan.validate_acceptance_gates(spec)
        validate_shell_syntax_checks(spec)
    except (OSError, ValueError) as e:
        print(f"INVALID: {e}", file=sys.stderr)
        sys.exit(1)
    print(f"OK: {spec_path} — {len(spec['categories'])} categories, "
          f"{len(spec['items'])} items, {len(spec['sessions'])} sessions, "
          f"infographic={spec['infographic']['type']}")
    # How parallel the dispatch graph actually is (S07 / PL-03). Reported here
    # unconditionally — this is the command an author runs — while
    # `validate_spec()` itself stays quiet unless the plan is a pure chain, so
    # the dozens of library callers that only want validation get no new noise.
    built = build_plan.with_integration_sessions(spec)
    rep = build_plan.parallelism_report(built)
    print(f"    parallelism: {build_plan.format_parallelism_report(rep)}")
    # Only worth listing when the plan is a CHAIN: on an already-parallel plan
    # every disjoint pair is noise, not a finding.
    if rep["max_width"] == 1 and rep["groupable"]:
        pairs = "; ".join(f"{a}+{b}" for a, b, _wa, _wb in rep["groupable"][:8])
        more = f" (+{len(rep['groupable']) - 8} more)" if len(rep["groupable"]) > 8 else ""
        print(f"    file-disjoint pairs that could share a parallel_group: {pairs}{more}")
    if rep["opaque"]:
        print(f"    no parseable `touches` (treated as conflicting with everything): "
              f"{', '.join(rep['opaque'])}")

if __name__ == "__main__":
    main()
