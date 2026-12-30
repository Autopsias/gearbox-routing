#!/usr/bin/env zsh
# Codex-only plan-harden smoke test. Walks the ported skill's
# Phase 0/2/3/4 loop (references/dual-harness-contract.md § 6.4, this port's
# SKILL.md) on a two-session fixture plan, with a REAL `codex exec` dispatch of
# the adversarial-review Codex skill.
#
#   ./harden-smoke.sh [workdir]        # default: a fresh mktemp -d
#
# Passes when: (1) the reviewer dispatch returns a Findings section, (2)
# model-lint fires with source=ssot and a real flag, (3) a hardening lands in
# BOTH sessions/s02.prompt.md and spec.json, (4) the rebuild-to-temp-dir diff
# is byte-identical, (5) the whole transcript audits clean of Claude model ids.
#
# Use the production reviewer. A refusal must fail the smoke test.
# This is the runnable form of the committed evidence file
# _plans/example-harness-plan-2026-07-28/_evidence/s05/harden-run.txt.
set -euo pipefail
HERE=${0:A:h}                                          # skills/plan-harden/codex/fixtures
ROOT=${HERE:h:h:h:h}                                    # harness root (holds skills/, scripts/, model-routing.yaml)
BUILD=$ROOT/skills/plan-builder/scripts/build_plan.py
LINT=$HERE/lint.py
APPLY=$HERE/apply.py
SSOT=$ROOT/model-routing.yaml
RESOLVER_DIR=$ROOT/scripts
TREE=${1:-$(mktemp -d)}
PLAN=./_plans/harden-smoke

step() { print -r -- ""; print -r -- "### $*"; }

# `codex exec` refuses to run outside a git repo, same precondition as the
# plan-execute/codex fixture.
mkdir -p "$TREE"
TREE=$(mktemp -d "$TREE/harden.XXXXXX")
cd "$TREE"
[[ -d .git ]] || { git init -q . && git config user.email fixture@local \
  && git config user.name fixture && print fixture > README.md \
  && git add README.md && git commit -qm init; }
python3 $BUILD $HERE/harden-smoke.spec.json $PLAN >/dev/null || exit 1
mkdir -p $PLAN/_codex

print -r -- "=== Codex-only plan-harden smoke test ==="
print -r -- "date:  $(date -u '+%Y-%m-%dT%H:%M:%SZ')"
print -r -- "codex: $(codex --version)"
print -r -- "tree:  $TREE"
print -r -- "plan:  $PLAN"

step "PHASE 0 — no external research or project review in this fixture"
step "PHASE 1 — no open decisions in this fixture"

step "PHASE 2 — adversarial review: real codex exec dispatch"
FINDINGS=$PLAN/_codex/adversarial-review.last-message.txt
STDERR=$PLAN/_codex/adversarial-review.stderr.txt

dispatch_review() {
  local model=$1 effort=$2 scope_note=$3
  print -r -- "\$ codex exec ... -m $model -c model_reasoning_effort=$effort -o $FINDINGS -"
  codex exec --sandbox read-only \
    -c project_doc_max_bytes=262144 \
    --ignore-user-config --ignore-rules -m $model -c model_reasoning_effort=$effort \
    -o $FINDINGS - > $STDERR 2>&1 <<EOF
Use \$adversarial-review to stress-test the plan at $PLAN/PLAN.html
(spec of record: $PLAN/spec.json). This is a plan-builder execution plan:
sessions, dependencies, verify gates, checkpoints, shipping actions.
Supported decision: whether to run this plan as-is. Review-only — do not
edit any file. $scope_note
EOF
  local rc=$?
  print -r -- "exit code: $rc"
  [[ $rc == 0 ]] && grep -q "^## Findings" "$FINDINGS"
}

dispatch_review gpt-6.3-astra medium ""

if [[ ! -s $FINDINGS ]]; then
  print -r -- "The reviewer failed to produce output — NO-CODEX for this run. See $STDERR."
  exit 1
fi

print -r -- "--- Findings output (verbatim) ---"
cat $FINDINGS
for label in blocking material minor; do
  n=$(grep -c "### \[$label\]" $FINDINGS 2>/dev/null || true)
  print -r -- "  $label: $n"
done

step "PHASE 2 seam — severity translation (never edited inside adversarial-review itself)"
print -r -- "  blocking -> 🔴 plan-killer   material -> 🟡 polish   minor -> 🟣 known-debt"

step "PHASE 3 — Klein premortem (inline reasoning, no model call — not scripted in this smoke test)"

step "PHASE 4.0 — model-selection sanity lint (source=ssot, resolve_route.resolve reused verbatim)"
LINT_JSON=$PLAN/_codex/model-lint.json
python3 $LINT $PLAN $SSOT $RESOLVER_DIR | tee $LINT_JSON

step "PHASE 4.3/4.4/4.5 — backport to spec.json, real rebuild, round-trip verification"
python3 $APPLY $PLAN $FINDINGS $LINT_JSON $BUILD

step "PROOF — the hardening tag lives in BOTH sessions/s02.prompt.md and spec.json"
sed -n '/## Work/,/## Implementation notes/p' $PLAN/sessions/s02.prompt.md
python3 -c "
import json
spec = json.load(open('$PLAN/spec.json'))
for s in spec['sessions']:
    if s['id'] == 's02':
        assert 'HARDENED' in s['prompt']
        print('spec.json contains the hardening tag')
"

step "PLAN-HARDEN-SUMMARY.md sidecar — written by this port, survives a rebuild"
python3 - "$PLAN" "$LINT_JSON" <<'PY'
import json, sys, datetime
plan_dir, lint_file = sys.argv[1], sys.argv[2]
lint = json.load(open(lint_file))
ts = datetime.datetime.now(datetime.timezone.utc).isoformat()
sidecar = f"""# /plan-harden run artifacts (Codex-only port)

Sidecar for the Codex `plan-harden` port's output on this plan-builder plan.
The plan-of-record is `spec.json`; harden edits are applied to
`sessions/*.prompt.md` and backported to `spec.json` in Phase 4. This file is
NOT regenerated by `build_plan.py`, so it survives a rebuild.

## /plan-harden Summary

**Run metadata**: timestamp {ts}, harness codex
**Phases run**: enrichment n/a (fixture tree), grill n/a (no decisions), adversarial (see Findings above), premortem (inline, not scripted here), model-lint {'✓ ' + str(len(lint['flags'])) + ' flags' if lint['flags'] else 'clean'} (source={lint['source']})

**Hand-off envelope**:
plan-harden:
  hardenings_applied: {1 + sum(f["session"] == "s02" for f in lint["flags"])}
  blockers_remaining: unassessed (fixture)
  premortem_class: n/a
  recommend_exit_now: n/a (fixture smoke test, not a real plan)
"""
open(f"{plan_dir}/PLAN-HARDEN-SUMMARY.md", "w").write(sidecar)
print(f"wrote {plan_dir}/PLAN-HARDEN-SUMMARY.md ({len(sidecar)} bytes)")
PY
cat $PLAN/PLAN-HARDEN-SUMMARY.md

step "TRANSCRIPT MODEL-ID AUDIT — must show only OpenAI models, zero Claude ids"
if grep -inE 'claude-(opus|sonnet|haiku)|claude-[0-9]|anthropic/|us\.anthropic\.' \
    $LINT_JSON $PLAN/sessions/s02.prompt.md $PLAN/spec.json $PLAN/PLAN-HARDEN-SUMMARY.md $FINDINGS; then
  print -r -- "FOUND — FAIL"
  exit 1
else
  print -r -- "none found — PASS"
fi

step "DONE"
