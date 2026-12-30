"""land_gate's gate-set digest: the cache key part every old-path land saved.

    pytest skills/plan-execute/scripts/test_land_gate.py -q
"""

import land_gate as lgt

GATES = [("ci-check", {"kind": "argv", "argv": ["make", "ci"], "cwd": ".", "timeout": 900,
                        "env_allowlist": ["B", "A"], "expect": {"tests": 3}, "indeterminate_exit": 2}),
         ("review", {"kind": "skill", "skill": "code-review"})]


def test_gate_set_digest_tells_null_expect_from_omitted_expect():
    # A declared-null `expect` fails the gate; an omitted one passes on exit code: different keys.
    bare = [("g", {"kind": "argv", "argv": ["x"]})]
    null = [("g", {"kind": "argv", "argv": ["x"], "expect": None})]
    assert lgt._gate_set_digest(bare) != lgt._gate_set_digest(null)


def test_gate_set_digest_unchanged_for_gates_without_args():
    # The value origin/main's formula gives (computed from `git show origin/main:.../land_gate.py`,
    # 2026-11-29). A changed value re-keys every gate set an old-path land in flight saved.
    assert lgt._gate_set_digest(GATES) == "516aa95b022c0f13"
    with_args = [GATES[0], ("review", {**GATES[1][1], "args": "--deep"})]
    assert lgt._gate_set_digest(with_args) != lgt._gate_set_digest(GATES)
    assert lgt._gate_set_digest(with_args) != lgt._gate_set_digest(
        [GATES[0], ("review", {**GATES[1][1], "args": "--quick"})])
