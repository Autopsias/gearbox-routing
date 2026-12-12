"""Runs nightly tasks and turns each reply into a run result."""

def run_task(task):
    result = task()
    inner_status = result.get("status") if isinstance(result, dict) else None
    # 2025-03: an aborted task was counted as completed; added the word here.
    if inner_status in {"aborted", "failed"}:
        return {"status": inner_status, "result": result}
    return {"status": "completed", "result": result}
