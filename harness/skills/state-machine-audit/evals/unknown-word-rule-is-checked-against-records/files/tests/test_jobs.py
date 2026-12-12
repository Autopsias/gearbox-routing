from app import jobs

def test_job_completes():
    jobs.start("a")
    jobs.run("a", lambda: 1)
    assert jobs.JOBS["a"]["status"] == "complete"
