# Explicit-state property checking (`scripts/property_checker.py`)

Use `scripts/property_checker.py` when a candidate lifecycle has pure (or system-edge-isolatable) Python transition functions. Instead of proving a hand-written diagram in a separate language, it runs BFS over the project's **real functions** and prints a shortest-step counterexample on any failure.

## When to reach for it

- **Step 4 (Verify each fault claim):** Drive the real transition functions across boundary inputs and crash/retry interleavings to confirm whether a suspected fault is reachable on HEAD.
- **Step 9 (Hand off):** Carry the passing `Model(...)` into the build plan's pytest suite so future guard removals fail in milliseconds.

## The six property kinds

1. **State (`init`):** Plain JSON-serialisable dict (or list of start dicts) so states hash canonically.
2. **Transitions (`actions`):** Each `Action(name, pre, apply, post, params)` wraps a real pure function (`apply` must not mutate its input — enforced by `pure`).
3. **Preconditions (`pre`, `refuses`):** Checked on every `(state, param)`. `apply` must accept when `pre` is true and refuse (`"throw"`, `"unchanged"`, or `"either"`) when `pre` is false. Forbidden steps accepted by the code are followed (marked `!`) so invariants still judge reachable off-model states.
4. **Postconditions (`post`):** One callable or list of `(before, after[, param])` clauses. Every changed field must be pinned by `post` or an invariant (`pinned:<action>` mutates changed fields to check; opt out per field only with a reasoned `free={field: "why"}` sentence).
5. **Invariants (`invariants`):** `Invariant(name, holds)` checked on every reachable state, including off-model states.
6. **Liveness (`liveness`):** `Liveness(name, from_pred, to_pred, fairness="strong"|"weak")` checked via Tarjan SCC only when exploration is exhaustive.

## Built-in anti-cheating checks

- **`values:<action>`:** When `params` supplies numeric values in live states, the checker fails unless `0`, a negative, a fraction, a refused value below min-accepted, and a refused value above max-accepted are all tried (unless `leaves_out="<reason >= 12 chars>"` explains why).
- **`pinned:<action>`:** Samples alternative values for every changed field; fails if an unpinned field can take a wrong value without tripping `post` or an invariant.
- **`pure` / `deadlock` / `coverage`:** Catches in-place input mutation, non-terminal states with no enabled step, and unreachable actions.

## Minimal usage

```python
import sys
from pathlib import Path

sys.path.insert(0, str(Path.home() / ".claude/skills/state-machine-audit/scripts"))
from property_checker import Action, Invariant, Liveness, Model, check_model, format_report

res = check_model(Model(name="my-machine", init=..., actions=[...], invariants=[...], liveness=[...]))
assert res["ok"], format_report(res)
```

Verify the bundled engine at any time with:

```bash
python3 <skill-dir>/scripts/property_checker.py --self-test
```
