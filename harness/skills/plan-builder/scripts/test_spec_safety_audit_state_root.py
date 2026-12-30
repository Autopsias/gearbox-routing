"""Where the audit looks for Council consultations, with and without the council skill."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import spec_safety_audit as audit  # noqa: E402


@pytest.fixture
def no_room(monkeypatch):
    monkeypatch.setitem(sys.modules, "room", None)   # `import room` then raises ModuleNotFoundError


def test_without_the_council_skill_there_is_nothing_to_audit(tmp_path, monkeypatch, no_room):
    # The public export has no council skill, and the audit stopped with ModuleNotFoundError there
    monkeypatch.setattr(audit, "COUNCIL_SCRIPTS", tmp_path / "council" / "scripts")
    root = audit.resolve_council_state_root()
    assert not root.exists() and not root.parent.exists()


def test_a_council_skill_without_its_room_module_is_still_an_error(tmp_path, monkeypatch, no_room):
    (tmp_path / "council" / "scripts").mkdir(parents=True)
    monkeypatch.setattr(audit, "COUNCIL_SCRIPTS", tmp_path / "council" / "scripts")
    with pytest.raises(ModuleNotFoundError):
        audit.resolve_council_state_root()
