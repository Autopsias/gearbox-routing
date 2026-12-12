def rebuild_index():
    return {"status": "ok"}

def sync_remote(lock_free=True):
    if not lock_free:
        return {"status": "skipped", "reason": "lock_unavailable"}
    return {"status": "ok"}
