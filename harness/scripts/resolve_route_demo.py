#!/usr/bin/env python3
"""Print and check every task route, including the escalation and refusal paths."""
import re
from pathlib import Path

from resolve_route import (
    EXHAUSTED, _default_ssot_path, _parse_task_classes, _sub_block, degrade, escalate, resolve,
)


def _walk(step, task, provider, base, ssot):
    seen = []
    current = base
    while current != EXHAUSTED:
        if current in seen:
            raise ValueError(f"{provider} {task}: cycle at {current}")
        seen.append(current)
        current = step(task, provider, current=current, ssot_path=ssot)
    assert step(task, provider, current=current, ssot_path=ssot) == EXHAUSTED
    return " -> ".join(f"{cell['model_id']}@{cell['native_effort']}" for cell in seen)


def _demo():
    ssot = _default_ssot_path()
    text = Path(ssot).read_text()
    providers = re.findall(r"^  ([\w-]+):", _sub_block(text, "providers", 0) or "", re.M)
    if not providers:
        raise ValueError("No routing providers")
    for provider in providers:
        print(f"=== {provider} ===")
        for task in _parse_task_classes(text):
            base = resolve(task, provider, ssot_path=ssot)
            up = _walk(escalate, task, provider, base, ssot)
            down = _walk(degrade, task, provider, base, ssot)
            print(f"{task}: {up} | unavailable: {down}")
    print("=== Codex reviews ===")
    lane = _sub_block(_sub_block(text, "codex_peer", 0) or "", "lane", 2) or ""
    for field in ("review_model", "review_effort", "review_fast"):
        match = re.search(rf"^    {field}:\s*(\S+)", lane, re.M)
        if not match:
            raise ValueError(f"Missing review setting {field}")
        print(field, match.group(1))


if __name__ == "__main__":
    _demo()
