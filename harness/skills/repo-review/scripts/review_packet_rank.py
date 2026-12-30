"""review_packet_rank.py — which files the packet budget sees first, and which copies it skips."""
from __future__ import annotations

from typing import Sequence

import review_packet_policy as rpp
import review_packet_types as rpt

_PRIORITY_DIRS = frozenset({"src", "tests", "test", "lib"})
_CI_FILES = frozenset({"makefile", ".gitlab-ci.yml", "tox.ini", "noxfile.py", "pyproject.toml", "package.json"})


def rank_key(rel: str) -> tuple[int, str]:
    """src/, tests/ and CI files first, then everything else; alphabetical inside a tier."""
    first = rel.split("/", 1)[0]
    is_ci = rel.startswith((".github/", ".circleci/")) or rel.lower() in _CI_FILES
    return (0 if (first in _PRIORITY_DIRS and "/" in rel) or is_ci else 1, rel)


def duplicate_omission(seen: dict[str, str], rel: str, sha256: str) -> rpt.OmissionRecord | None:
    """Skip a mirrored copy (same name, same bytes, other folder) of a bound file; name the first path."""
    first = seen.setdefault(sha256, rel)
    if first == rel or first.rsplit("/", 1)[-1] != rel.rsplit("/", 1)[-1]:
        return None  # only a mirror (same file name, other folder) is a copy; two small files that happen to match stay
    return rpt.OmissionRecord(rel, "duplicate_of", f"same SHA-256 as {first}")


def append_capped_omissions(omissions: list[rpt.OmissionRecord], capped: Sequence[str], max_files: int) -> None:
    for rel in capped:
        excluded = rpp.classify_excluded_relpath(rel)
        omissions.append(
            rpt.OmissionRecord(rel, excluded[0], excluded[1]) if excluded is not None
            else rpt.OmissionRecord(rel, "file_cap_exceeded", f"omitted by max_files={max_files}")
        )
