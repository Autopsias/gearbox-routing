"""Which versions of the cirun workflow file may judge a run (contract section 4)."""
import cirun_lib as L

# Versions that were on main and must not judge again: after a spot rerun they can report a stale pass
# (fixed in 847b7f93). Add a blob here to withdraw a bad version of the workflow.
REVOKED = frozenset({"09ed395fdfbb1074a89c657f058d0ed2a87bf9ea", "b4cae295e7ddc30e3fc740d10e4b0b0deae6382c"})


def main_blobs(top, ref, path):
    """Blobs path had on the first-parent history of ref (newest 50 commits that touched it). Any git error gives an empty set: refuse."""
    cp = L.run(["git", "log", "--first-parent", "-n", "50", "--format=%H", ref, "--", path], cwd=top)
    out = set()
    for c in cp.stdout.split() if cp.returncode == 0 else []:
        r = L.run(["git", "rev-parse", "--verify", "-q", f"{c}:{path}"], cwd=top)
        if r.returncode == 1:  # the commit deleted the file: no blob to accept
            continue
        if r.returncode:
            return set()
        out.add(r.stdout.strip())
    return out - REVOKED
