---
tags: [skill-creator]
max_turns: 40
timeout_seconds: 1200
allowed_tools: [Read, Glob, Grep, Skill, Write, Edit, Bash]
---

I want app/executor.py to fail a task on any status word it does not know. is that safe to switch on now? data/run_records.jsonl is last week's export from production.

Input files: README.md, app/executor.py, app/jobs.py, app/tasks.py, app/worker.py, data/run_records.jsonl, scripts/nightly.sh, scripts/poll_job.py, tests/test_jobs.py
