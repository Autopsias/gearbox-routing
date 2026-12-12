"""Client: waits for a REST job. Ships with the desktop tool, not with the server."""
import time

def wait(fetch, job_id):
    while True:
        status = fetch(job_id)["status"]
        if status in ("complete", "failed"):
            return status
        time.sleep(1)
