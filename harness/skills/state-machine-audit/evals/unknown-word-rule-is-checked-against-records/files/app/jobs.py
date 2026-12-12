"""REST job store. In memory."""
JOBS = {}

def start(job_id):
    JOBS[job_id] = {"status": "pending"}

def run(job_id, work):
    job = JOBS[job_id]
    job["status"] = "processing"
    try:
        job["result"] = work()
        job["status"] = "complete"
    except Exception as exc:  # boundary
        job["status"] = "failed"
        job["error"] = str(exc)
