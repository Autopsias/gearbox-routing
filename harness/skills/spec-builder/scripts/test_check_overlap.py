"""check_overlap.py: a shared run of 12 words fails, 11 passes, an empty outside folder is refused (not a pass)."""
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent / "check_overlap.py"
TWELVE = "one two three four five six seven eight nine ten eleven twelve"
ELEVEN = " ".join(TWELVE.split()[:11])


def run(tmp, ours, theirs, extra=None):
    (tmp / "o").mkdir()
    (tmp / "t").mkdir()
    (tmp / "o" / "a.md").write_text(ours)
    if theirs is not None:
        (tmp / "t" / "b.md").write_text(theirs)
    for name, body in (extra or {}).items():
        (tmp / "t" / name).write_text(body)
    return subprocess.run([sys.executable, str(SCRIPT), str(tmp / "o"), str(tmp / "t")], capture_output=True, text=True)


@pytest.mark.parametrize("ours,theirs,code,text", [
    (f"We say: {TWELVE}. Then more.", f"# Other\n{TWELVE.upper()} tail", 1, "SHARED"),  # case and punctuation do not hide a copy
    (f"{ELEVEN} and different ending words here", f"{TWELVE} x", 0, "0 shared"),  # one word short
    ("nothing in common with it at all, truly nothing here", f"{TWELVE}", 0, "0 shared"),
    (TWELVE, None, 2, "REFUSED"),  # an empty outside folder proves nothing
])
def test_overlap(tmp_path, ours, theirs, code, text):
    r = run(tmp_path, ours, theirs)
    assert r.returncode == code and text in r.stdout, r.stdout


def shared_lines(r):
    return [ln for ln in r.stdout.splitlines() if ln.startswith("SHARED")]


def test_passage_crossing_files_is_split(tmp_path):
    # a passage that runs from b.md into c.md: each report names the file that holds it in full
    w = [f"w{i}" for i in range(26)]
    r = run(tmp_path, " ".join(w), " ".join(w[:16]), {"c.md": " ".join(w[10:])})  # b.md holds w0-15, c.md holds w10-25
    hits = shared_lines(r)
    assert r.returncode == 1 and len(hits) == 2, r.stdout
    assert "b.md" in hits[0] and "c.md" not in hits[0] and "c.md" in hits[1] and "b.md" not in hits[1], hits


def test_passage_held_by_two_files_names_the_same_one(tmp_path):
    r = run(tmp_path, TWELVE, TWELVE, {"z.md": TWELVE})
    hits = shared_lines(r)
    assert len(hits) == 1 and "b.md" in hits[0], r.stdout
