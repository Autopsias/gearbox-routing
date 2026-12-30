# Your repositories: limits and open leads

Copy this file to `repos.md` and fill it with your own measurements from `ci_time.py` over 30 days.
A **lead** is a place to look, with the evidence so far. It is not a proven win.
Delete a lead when its pull request merges or when it fails the proof.

"Wait" is the median time from the first check to the last check of one pull request commit.

## Work on these

| Repository | Wait | Hours in 30 days | Limits to respect | Leads, largest first |
|---|---|---|---|---|
| example-app | 12.0 min | 40 | The merge tool needs a check named `verify`: keep that name on the last job. | (1) One test file takes 140 s: split it. (2) `main` repeats a tree that the pull request tested. |

## What CI may cost

Write your own limit here, with the date, and the real cost of the last 30 days from your bill.
