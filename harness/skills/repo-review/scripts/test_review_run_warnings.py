"""finalize_report carries an ignored_changed warning into the run report."""
from __future__ import annotations

from unittest import mock

import review_packet_types as rpt
import review_run_types as rrt


def test_ignored_changed_warning_reaches_report_and_transcript() -> None:
    ok = rpt.IntegrityCheckResult(True, "integrity_verified", warnings=("ignored_changed: notes/.cache/x.log",))
    transcript: list[str] = []
    sel = mock.Mock(reviewers=())
    packet = mock.Mock(trust_mode="untrusted", packet_digest="d", dimensions=())
    packet.revision.snapshot_digest = "s"
    packet.to_dict.return_value = {}
    with mock.patch.object(rrt.rp, "verify_packet_integrity", return_value=ok):
        report = rrt.finalize_report(
            selection=sel, packet=packet, execution_mode="m", coordinator_role="c", records=[], missing=[],
            max_concurrent=0, stale=False, stale_reason=None, stale_detected_at=None,
            stopped_reason="no_reviewers", transcript=transcript,
        )
    assert report.stale is False
    assert report.to_dict()["warnings"] == ["ignored_changed: notes/.cache/x.log"]
    assert any("snapshot_warning ignored_changed" in line for line in transcript)
