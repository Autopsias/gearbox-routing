"""Live production probe heartbeat collector for First Mate (plan spend-anomalies-and-live-prod-probes, pr-01).

collect_alerts.py is close to its 500-line file-size cap, so live-probe alert
collection lives in this sibling module and is called from collect_alerts.collect().

Each entry in top-level `config["live_probes"]` names a production app and its
local heartbeat JSON file under PROBES_ROOT (~/.gearbox-state/probes). Heartbeats are
read-only; emitted `act` alerts are also archived under an exclusive flock in
PROBES_ROOT/alerts-archive.jsonl (90-day retention) so hourly snapshot.json
overwrites never erase catch evidence.
"""

from __future__ import annotations

import fcntl
import json
import math
import os
import sys
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import schedule

PROBES_ROOT = Path.home() / ".gearbox-state" / "probes"
DEFAULT_MAX_AGE_HOURS = 30.0
MAX_FUTURE_SKEW_SECONDS = 300.0
ARCHIVE_FILENAME = "alerts-archive.jsonl"
ARCHIVE_RETENTION_DAYS = 90
JOB_NAME = "live-probes"


def _clean_str(value: str) -> str:
    return value.encode("utf-8", errors="replace").decode("utf-8")


def _clean_fix_command(raw: object) -> str | None:
    if isinstance(raw, str) and raw:
        return _clean_str(raw)
    return None


def _alert(repo: str, text: str, fix_command: object) -> dict:
    return {
        "source": "live-probe",
        "severity": "act",
        "text": _clean_str(text),
        "fix_command": _clean_fix_command(fix_command),
        "repo": _clean_str(repo),
    }


def _parse_aware_ts(raw: str) -> datetime | None:
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None or dt.utcoffset() is None:
        return None
    return dt


def _prune_archive_lines(lines: list[str], now: datetime) -> list[str]:
    max_age_s = ARCHIVE_RETENTION_DAYS * 86400.0
    kept: list[str] = []
    for raw in lines:
        stripped = raw.strip()
        if not stripped:
            continue
        try:
            rec = json.loads(stripped)
        except (ValueError, RecursionError):
            kept.append(stripped)
            continue
        if not isinstance(rec, dict):
            kept.append(stripped)
            continue
        ts_val = rec.get("ts")
        if isinstance(ts_val, str):
            ts_dt = _parse_aware_ts(ts_val)
            if ts_dt is not None and (now - ts_dt).total_seconds() > max_age_s:
                continue
        kept.append(stripped)
    return kept


@contextmanager
def _exclusive(target: Path, probes_root: Path):
    root = probes_root.resolve()
    lock_path = (root / f"{target.name}.lock").resolve()
    if not lock_path.is_relative_to(root):
        raise OSError(f"lock path escapes probes root: {lock_path}")
    with open(lock_path, "a", encoding="utf-8") as lock_fh:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)


def _archive_alerts(records: list[dict], now: datetime) -> None:
    if not records:
        return
    try:
        probes_root = PROBES_ROOT.resolve()
        probes_root.mkdir(parents=True, exist_ok=True)
        archive_path = (probes_root / ARCHIVE_FILENAME).resolve()
        if not archive_path.is_relative_to(probes_root):
            return
        with _exclusive(archive_path, probes_root):
            existing = (
                archive_path.read_text(encoding="utf-8", errors="replace").split("\n")
                if archive_path.is_file()
                else []
            )
            kept = _prune_archive_lines(existing, now)
            new_lines = [json.dumps(rec, ensure_ascii=False) for rec in records]
            payload = _clean_str("\n".join(kept + new_lines) + "\n")
            tmp_fd, tmp_name = tempfile.mkstemp(dir=probes_root, prefix=".alerts-archive-", suffix=".tmp")
            try:
                with os.fdopen(tmp_fd, "w", encoding="utf-8") as tmp_fh:
                    tmp_fh.write(payload)
                    tmp_fh.flush()
                os.replace(tmp_name, archive_path)
            except BaseException:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
                raise
    except Exception as exc:  # noqa: BLE001 — archive failure must never drop live alerts
        print(f"collect_live_probes: failed to archive alerts: {_clean_str(str(exc))}", file=sys.stderr)


def _parse_max_age_hours(entry: dict) -> float | None:
    if "max_age_hours" not in entry or entry["max_age_hours"] is None:
        return DEFAULT_MAX_AGE_HOURS
    raw = entry["max_age_hours"]
    if isinstance(raw, bool):
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    return val if math.isfinite(val) and val > 0 else None


def _load_heartbeat(
    name: str,
    raw_hb: object,
    probes_root: Path,
    fix_command: str | None,
) -> tuple[dict | None, tuple[dict, str] | None]:
    if not isinstance(raw_hb, str) or not raw_hb.strip():
        return None, (_alert(name, f"live probe {name!r} has no heartbeat path configured", fix_command), "invalid_path")

    try:
        hb_path = Path(raw_hb).expanduser().resolve()
    except (OSError, ValueError, RuntimeError) as exc:
        return None, (_alert(name, f"live probe {name!r} has invalid heartbeat path: {exc}", fix_command), "invalid_path")

    if not hb_path.is_relative_to(probes_root) or hb_path == probes_root:
        return None, (_alert(name, f"live probe {name!r} heartbeat path escapes probes root: {raw_hb}", fix_command), "path_escape")

    if not hb_path.is_file():
        return None, (_alert(name, f"live probe {name!r} heartbeat missing at {hb_path}", fix_command), "missing")

    try:
        raw_text = hb_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return None, (_alert(name, f"live probe {name!r} heartbeat unreadable: {exc}", fix_command), "unreadable")

    try:
        data = json.loads(raw_text)
    except (ValueError, RecursionError):
        return None, (_alert(name, f"live probe {name!r} heartbeat is not valid JSON", fix_command), "malformed_json")

    if not isinstance(data, dict):
        return None, (_alert(name, f"live probe {name!r} heartbeat JSON must be an object", fix_command), "malformed_json")

    return data, None


def _validate_heartbeat(
    name: str,
    data: dict,
    max_hours: float,
    now: datetime,
    fix_command: str | None,
) -> tuple[dict | None, str | None]:
    ts_raw = data.get("ts")
    status = data.get("status")
    summary = data.get("summary")
    if (
        not isinstance(ts_raw, str) or not ts_raw.strip()
        or not isinstance(status, str) or not status.strip()
        or not isinstance(summary, str)
    ):
        return _alert(name, f"live probe {name!r} heartbeat is missing required fields (ts, status, summary)", fix_command), "missing_fields"

    ts_dt = _parse_aware_ts(ts_raw)
    if ts_dt is None:
        return _alert(name, f"live probe {name!r} heartbeat timestamp is invalid or timezone-naive: {ts_raw!r}", fix_command), "invalid_ts"

    age_s = (now - ts_dt).total_seconds()
    if age_s < -MAX_FUTURE_SKEW_SECONDS:
        return _alert(name, f"live probe {name!r} heartbeat timestamp is in the future ({-age_s:.0f}s ahead)", fix_command), "future_ts"

    if age_s > max_hours * 3600.0:
        return _alert(name, f"live probe {name!r} heartbeat is stale ({age_s / 3600.0:.1f}h old, limit {max_hours:g}h)", fix_command), "stale"

    if status != "ok":
        clean_summary = _clean_str(summary)
        detail = f": {clean_summary}" if clean_summary else ""
        return _alert(name, f"live probe {name!r} failed (status={status!r}){detail}", fix_command), "probe_failed"

    return None, None


def _evaluate_probe(entry: dict, probes_root: Path, now: datetime) -> tuple[dict | None, str | None]:
    name = _clean_str(str(entry.get("name") or "unknown"))
    fix_command = _clean_fix_command(entry.get("fix_command"))
    max_hours = _parse_max_age_hours(entry)
    if max_hours is None:
        return _alert(name, f"live probe {name!r} has invalid max_age_hours: {entry.get('max_age_hours')!r}", fix_command), "invalid_config"

    data, load_err = _load_heartbeat(name, entry.get("heartbeat"), probes_root, fix_command)
    if load_err is not None:
        return load_err
    if data is None:
        return _alert(name, f"live probe {name!r} heartbeat unreadable", fix_command), "unreadable"
    return _validate_heartbeat(name, data, max_hours, now, fix_command)


def _safe_evaluate_probe(entry: dict, probes_root: Path, now: datetime) -> tuple[dict | None, str | None]:
    try:
        return _evaluate_probe(entry, probes_root, now)
    except Exception as exc:  # noqa: BLE001 — isolate per-probe faults so collect() never drops sibling alerts
        name = _clean_str(str(entry.get("name") or "unknown"))
        fix_command = _clean_fix_command(entry.get("fix_command"))
        return _alert(name, f"live probe {name!r} evaluation failed: {exc}", fix_command), "probe_error"


def _archive_record(emitted: dict, reason: str | None, now: datetime) -> dict:
    return {
        "ts": now.isoformat(),
        "repo": emitted["repo"],
        "source": emitted["source"],
        "severity": emitted["severity"],
        "text": emitted["text"],
        "reason": reason,
    }


def live_probe_alerts(config: dict | None = None, now: datetime | None = None) -> list[dict]:
    """Evaluate configured live_probes heartbeats and archive any emitted act alerts."""
    raw_probes = config.get("live_probes") if isinstance(config, dict) else None
    if not raw_probes:
        return []
    if JOB_NAME not in schedule.JOBS or not schedule.installed(JOB_NAME):
        # Another job writes a "heartbeat" entry, so its alert must not depend on the live-probes job.
        raw_probes = [e for e in raw_probes if isinstance(e, dict) and e.get("kind") == "heartbeat"]
        if not raw_probes:
            return []

    now_dt = now if now is not None else datetime.now(timezone.utc)
    alerts: list[dict] = []
    archive_records: list[dict] = []

    if not isinstance(raw_probes, list):
        emitted = _alert(
            "live-probes",
            f"live_probes config must be a list, got {type(raw_probes).__name__}",
            None,
        )
        alerts.append(emitted)
        archive_records.append(_archive_record(emitted, "invalid_config", now_dt))
        _archive_alerts(archive_records, now_dt)
        return alerts

    probes_root = PROBES_ROOT.resolve()
    for idx, entry in enumerate(raw_probes):
        if not isinstance(entry, dict):
            emitted = _alert(
                "live-probes",
                f"live_probes[{idx}] must be an object, got {type(entry).__name__}",
                None,
            )
            reason: str | None = "invalid_config"
        else:
            emitted, reason = _safe_evaluate_probe(entry, probes_root, now_dt)
        if emitted is not None:
            alerts.append(emitted)
            archive_records.append(_archive_record(emitted, reason, now_dt))

    if archive_records:
        _archive_alerts(archive_records, now_dt)
    return alerts
