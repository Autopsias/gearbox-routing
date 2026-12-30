"""Use the executor's criteria format only when the session runs acceptance-closeout."""
import sys
from copy import deepcopy
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_plan  # noqa: E402
from schema_check_harness import BASE, sess  # noqa: E402


@pytest.mark.parametrize("prompt", ["Criteria:\n1. It works.", None])
def test_build_rejects_missing_heading_before_writing(tmp_path, prompt):
    spec = deepcopy(BASE)
    sess(spec, "s10").update(acceptance_review=True, prompt=prompt,
                            verify={"gates": ["acceptance-closeout"]})
    target = tmp_path / "plan"
    with pytest.raises(ValueError, match="s10.*acceptance-closeout.*criteria list not found"):
        build_plan.build(spec, target)
    assert not target.exists()


def test_inherited_closeout_checks_numbering_unless_overridden():
    spec = deepcopy(BASE)
    spec["phases"] = [{"id": "p1", "title": "Check", "verify": {"gates": ["acceptance-closeout"]}}]
    session = sess(spec, "s10")
    session.update(phase="p1", verify={"require_evidence": True},
                   prompt="## Acceptance criteria\n1. First.\n3. Third.")
    with pytest.raises(ValueError, match="s10.*criteria must be numbered"):
        build_plan._print_shipping_dry_run(spec, None)

    session["verify"]["gates"] = ["code-review-gate"]
    build_plan.validate_acceptance_gates(spec)
    del session["verify"]["gates"]
    session["prompt"] = "Acceptance criteria:\n1. First.\n2. After-landing measurement."
    build_plan.validate_acceptance_gates(spec)
