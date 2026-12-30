"""Patience with GitHub: one short fault must not send a long test run to the Mac (contract section 10)."""
import sys
from datetime import timedelta

import cirun_lib as L
from cirun_lib import Fail


RUN_WAIT_S = 1800  # the run is on AWS and goes on without us: a lost connection waits this long (owner decision)


def patient(st, call, limit=120):
    """call(), again every 15 s while GitHub gives a connection or login error; after `limit` seconds that error stands (owner decision)."""
    start = L.now()
    for left in range(limit // 15, -1, -1):
        try:
            return call()
        except Fail as f:
            if f.reason not in ("network", "auth") or "not installed" in f.msg or not left or L.now() - start >= timedelta(seconds=limit):
                raise
            st.errors.append(f.msg)
            print(f"cirun: GitHub error, next try in 15 s: {f.msg}", file=sys.stderr)
            L.sleep(15)


def fetch_result(st, download, online):
    """download(); when it fails, wait until online() answers and download once more: a finished run must not start again on the Mac."""
    try:
        download()
    except Fail:
        patient(st, online, RUN_WAIT_S)
        download()
