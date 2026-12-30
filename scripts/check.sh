#!/usr/bin/env bash
# The whole verification suite, run the same way locally and in CI.
# Needs: ruff, mypy, pytest, pytest-xdist (pyproject.toml, extra "dev"); node and gitleaks are optional locally.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
export PYTHONDONTWRITEBYTECODE=1

step() { printf '\n== %s\n' "$*"; "$@"; }

step bash claude/scripts/verify-routing.sh --full --strict
step ruff check scripts claude
step mypy --ignore-missing-imports scripts claude
step pytest -q -p no:cacheprovider -n auto claude scripts

# These two suites clear a brief with a real gitleaks scan before it goes to another vendor.
council=(harness/skills/trust-review/scripts/test_council_{reviewer,select}.py)
skip=()
if ! command -v gitleaks >/dev/null 2>&1; then
    if [ -n "${CI:-}" ]; then
        echo "FAIL: gitleaks is required in CI" >&2
        exit 1
    fi
    echo "SKIP: gitleaks not found (${council[*]})"
    skip=("${council[@]/#/--ignore=}")
fi

# harness/ is a synced copy of a private deployment, so only its fast, portable
# suites run here. The rest (plan-execute takes ~35 min) expect macOS or tools a
# CI runner lacks; run those locally if you change harness/.
step pytest -q -p no:cacheprovider -n auto ${skip[@]+"${skip[@]}"} \
    harness/skills/plan-builder/scripts harness/skills/routing-retro/scripts \
    harness/skills/trust-review/scripts harness/skills/trust-review/references/scripts \
    harness/skills/trust-run/scripts \
    harness/skills/{mcp-review,ci-speed,repo-tidy,followups} harness/scripts/test_followup.py \
    harness/skills/repo-review/scripts/test_repo_inventory.py \
    harness/hooks/test_{git_tree_guard,turnend_guard,verify_state_guard,context_tokens,instructions_inventory,improve_nudge,agent_elapsed_nag}.py
# Their assertions live in main(), which pytest does not call.
step python3 harness/hooks/test_routing_cadence_check.py
step python3 harness/hooks/test_agent_elapsed_nag.py

if command -v node >/dev/null 2>&1; then
    step node --test harness/skills/plan-builder/scripts/test_dashboard_status.js
elif [ -n "${CI:-}" ]; then
    echo "FAIL: node is required in CI" >&2
    exit 1
else
    echo "SKIP: node not found (dashboard status test)"
fi

step python3 scripts/check_inventory.py
echo
echo "check.sh: all checks passed"
