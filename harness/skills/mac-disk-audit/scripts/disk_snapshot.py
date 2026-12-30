#!/usr/bin/env python3
"""Read-only snapshot of Mac disk usage and reclaimable developer targets.

Measures APFS Container Free Space (authoritative bytes + decimal GB), Docker/VM
disks, rebuildable caches, git worktree roots (including unregistered folders
invisible to `git worktree list`), plan session environments, and scratch/protected roots. Deletes nothing.

    disk_snapshot.py                        # read-only snapshot (minutes under load)
    disk_snapshot.py --save                 # store snapshot and show deltas
    disk_snapshot.py --include-protected    # also walk million-file KEEP stores
    disk_snapshot.py --top ~                # 1-level drill-down (skips cloud)
    disk_snapshot.py --real DIR [DIR ...]   # what deleting these folders together gives back
"""
from __future__ import annotations

import argparse
import concurrent.futures
import datetime
import json
import os
import re
import subprocess
import threading
from pathlib import Path

import session_temp
from real_gain import print_real_gain

HOME = Path.home()
STATE_DIR = HOME / ".machine-governor" / "disk-audit"
REPO_ROOTS = tuple(Path(p).expanduser() for p in os.environ.get("REPO_ROOTS", "~/code:~/projects:~/src").split(":"))
CLOUD_SKIP_PREFIXES = ("OneDrive", "Google Drive", "Dropbox", "Box")
CLOUD_SKIP_NAMES = frozenset({"CloudStorage", "Mobile Documents", "Containers", "Group Containers"})
FREE_GB_CUTS = (50.0, 25.0)  # WARN below 50 GB, HIGH below 25 GB
DU_TIMEOUT_S = 60
DU_SPLITS = 10  # levels to go down when a folder is too large for one `du`
DU_SLOTS = threading.Semaphore(6)  # `du` processes at one time, over all callers
COLIMA_SLACK_GB = 5.0


def run_cmd(cmd: list[str], timeout: int = 30) -> str:
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return res.stdout if res.returncode == 0 else ""


def du_kb(path: Path) -> int | None:
    """Allocated KiB. A folder that is too large for one `du` is measured child by child: one `du`
    of ~/orca/workspaces and ~/.gearbox-state (80 and 100 GB) never ended in 300 s, so the rows that grew most
    had no number. None when a part stays unmeasured (never silently 0 on cut walk)."""
    total, level = 0, [path]
    for _ in range(DU_SPLITS):
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            sizes = list(pool.map(_du_once, level))
        total += sum(kb for kb in sizes if kb is not None)
        parts = [_split(p) for p, kb in zip(level, sizes) if kb is None]
        if not parts:
            return total
        if any(not folders and not files_kb for folders, files_kb in parts):
            return None  # nothing readable inside: it stays unmeasured
        total += sum(files_kb for _, files_kb in parts)
        level = [f for folders, _ in parts for f in folders]
        if not level:
            return total
    return None


def _split(path: Path) -> tuple[list[Path], int]:
    """(folders in ``path``, KiB of the files directly in it)."""
    folders, kb = [], 0
    try:
        for entry in os.scandir(path):
            if entry.is_dir(follow_symlinks=False):
                folders.append(Path(entry.path))
            else:
                kb += entry.stat(follow_symlinks=False).st_blocks // 2
    except OSError:
        return [], 0
    return folders, kb


def _du_once(path: Path) -> int | None:
    if not path.exists():
        return 0
    try:
        with DU_SLOTS:
            res = subprocess.run(["du", "-skx", str(path)], capture_output=True, text=True, timeout=DU_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return None
    except OSError:
        return 0
    if res.returncode not in (0, 1) or not res.stdout:
        return 0
    first = res.stdout.splitlines()[0].split()
    return int(first[0]) if first and first[0].isdigit() else 0


def colima_slack_line(disk_kb: int | None, df_out: str) -> str:
    """Empty space that the Colima disk file still holds on the Mac ("" when it is small)."""
    if disk_kb == 0:
        return ""
    used = df_out.split()[-1] if df_out.split() else ""
    if disk_kb is None or not used.isdigit():
        return "Colima empty space: not measured (Colima is stopped or did not answer)"
    slack_gb = (disk_kb * 1024 - int(used)) / 1e9
    if slack_gb < COLIMA_SLACK_GB:
        return ""
    return f"Colima holds {slack_gb:.0f} GB of empty space: `colima ssh -- sudo fstrim -av` returns it and deletes nothing"


def skipped_child(parent: Path, child: Path) -> bool:
    """Cloud and container folders, and ~/Library under ~ (it has its own --top run)."""
    return should_skip_cloud(child) or (parent == HOME and child.name == "Library")


def top_children_kb(parent: Path, limit: int = 10) -> tuple[list[tuple[str, int]], list[str]]:
    """Children of ``parent`` by size, one `du` each; returns (rows, names that timed out)."""
    if not parent.is_dir():
        return [], []
    children = [e for e in parent.iterdir() if not e.is_symlink() and not skipped_child(parent, e)]
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        kbs = list(pool.map(du_kb, children))
    rows = [(c.name, kb) for c, kb in zip(children, kbs) if kb]
    rows.sort(key=lambda item: item[1], reverse=True)
    return rows[:limit], sorted(c.name for c, kb in zip(children, kbs) if kb is None)


def kb_to_gb(kb: int) -> float:
    return (kb * 1024) / 1e9


def free_level(free_gb: float) -> str:
    warn_below, high_below = FREE_GB_CUTS
    if free_gb < high_below:
        return "HIGH"
    return "WARN" if free_gb < warn_below else "ok"


def parse_diskutil(out: str) -> dict[str, int]:
    parsed: dict[str, int] = {}
    for key, label in (("total_bytes", "Container Total Space"), ("free_bytes", "Container Free Space")):
        m = re.search(rf"{label}:\s+[\d.]+\s+\w+\s+\((\d+)\s+Bytes\)", out)
        if m:
            parsed[key] = int(m.group(1))
    return parsed


def parse_df_avail_gib(out: str) -> float:
    lines = [ln.split() for ln in out.splitlines() if ln.strip()]
    if len(lines) >= 2 and len(lines[1]) >= 4 and lines[1][3].isdigit():
        return int(lines[1][3]) / (1024 * 1024)
    return 0.0


def parse_docker_df(out: str) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for line in out.split("\n"):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        rows.append({
            "type": str(obj.get("Type", "")),
            "total": str(obj.get("TotalCount", "")),
            "active": str(obj.get("Active", "")),
            "size": str(obj.get("Size", "")),
            "reclaimable": str(obj.get("Reclaimable", "")),
        })
    return rows


def should_skip_cloud(path: Path) -> bool:
    name = path.name
    return name in CLOUD_SKIP_NAMES or name.startswith(CLOUD_SKIP_PREFIXES)


def find_main_repos(roots: tuple[Path, ...]) -> list[Path]:
    found: set[Path] = set()
    for root in roots:
        if not root.is_dir():
            continue
        if (root / ".git").is_dir():
            found.add(root.resolve())
        try:
            for child in root.iterdir():
                if child.is_dir() and not child.is_symlink() and (child / ".git").is_dir():
                    found.add(child.resolve())
        except OSError:
            continue
    return sorted(found)


def find_unregistered_wt_dirs(porcelain: str, wt_subdirs: list[Path]) -> list[Path]:
    """Subdirs that are neither a registered worktree nor an ancestor of a nested one (e.g. g1/s01)."""
    registered = {Path(ln[9:]).resolve() for ln in porcelain.splitlines() if ln.startswith("worktree ")}
    out: list[Path] = []
    for sub in wt_subdirs:
        rp = sub.resolve()
        if not any(reg == rp or rp in reg.parents for reg in registered):
            out.append(sub)
    return sorted(out)


def scan_worktrees(repos: list[Path]) -> tuple[list[tuple[str, int]], list[tuple[str, int]], list[str]]:
    """(sized roots, sized unregistered dirs, labels whose `du` timed out)."""
    wt_roots: list[tuple[str, Path]] = []
    unregistered: list[Path] = []
    for repo in repos:
        porcelain = run_cmd(["git", "-C", str(repo), "worktree", "list", "--porcelain"], timeout=15)
        for rel in (".plan-worktrees", ".claude/worktrees"):
            wt_dir = repo / rel
            if not wt_dir.is_dir():
                continue
            wt_roots.append((f"{repo.name}/{rel}", wt_dir))
            if porcelain:
                subdirs = [p for p in wt_dir.iterdir() if p.is_dir() and not p.is_symlink()]
                unregistered.extend(find_unregistered_wt_dirs(porcelain, subdirs))
    orca = HOME / "orca" / "workspaces"
    if orca.is_dir():
        wt_roots.append(("~/orca/workspaces", orca))
    sized_roots, roots_to = collect_named_kb(wt_roots, min_kb=102_400)
    unreg_pairs = [(f"{p.parent.parent.name}/{p.parent.name}/{p.name}", p) for p in unregistered]
    sized_unreg, unreg_to = collect_named_kb(unreg_pairs, min_kb=1)
    return sized_roots, sized_unreg, roots_to + unreg_to


def check_uv_locks() -> list[str]:
    held: list[str] = []
    for cand in (HOME / ".cache" / "uv" / ".lock", HOME / ".cache" / "uv-shared" / ".lock"):
        if cand.exists() and run_cmd(["lsof", str(cand)], timeout=5).strip():
            held.append(str(cand.parent))
    return held


def merge_timed_out_buckets(
    buckets_kb: dict[str, int], prev_map: dict[str, int], timed_out_labels: list[str]
) -> dict[str, int]:
    merged = dict(buckets_kb)
    for lbl in timed_out_labels:
        prev_val = prev_map.get(lbl)
        if isinstance(prev_val, int):
            merged.setdefault(lbl, prev_val)
        if lbl in ("~/.cache", "~/Library/Caches"):
            prefix = lbl + "/"
            for k, v in prev_map.items():
                if k.startswith(prefix) and isinstance(v, int):
                    merged.setdefault(k, v)
    return merged


def format_delta_gb(now_bytes: int, prev_bytes: int | None) -> str:
    return "" if prev_bytes is None else f" ({(now_bytes - prev_bytes) / 1e9:+.2f} GB vs last)"


def load_previous() -> dict[str, object] | None:
    latest = STATE_DIR / "latest.json"
    if not latest.is_file():
        return None
    try:
        data = json.loads(latest.read_text())
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def history_line(free_bytes: int, now: datetime.datetime | None = None) -> str:
    """How fast the free space falls and on how many days it was low, from saved snapshots.
    The disk filled 5 times in December 2026 and no report said so."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    readings: list[tuple[datetime.datetime, int]] = []
    for snap in STATE_DIR.glob("snapshot-*.json"):
        try:
            at = datetime.datetime.strptime(snap.stem, "snapshot-%Y%m%dT%H%M%SZ").replace(tzinfo=datetime.timezone.utc)
            free = json.loads(snap.read_text(encoding="utf-8"))["free_bytes"]
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if isinstance(free, int):
            readings.append((at, free))
    parts = []
    if readings:
        at, free = max(readings)
        if free > free_bytes:
            parts.append(f"Free space fell {(free - free_bytes) / 1e9:.0f} GB in {(now - at).total_seconds() / 3600:.0f} h.")
    high_below = FREE_GB_CUTS[1]
    low_days = {at.date() for at, free in [*readings, (now, free_bytes)]
                if free / 1e9 < high_below and (now - at).days < 30}
    if low_days:
        parts.append(f"Low (below {high_below:.0f} GB) on {len(low_days)} day(s) in the last 30.")
    if len(low_days) > 1:
        parts.append("It repeats: name what grew before you offer a cleanup.")
    return " ".join(parts)


def save_snapshot(payload: dict[str, object]) -> Path:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    stamped = STATE_DIR / f"snapshot-{stamp}.json"
    text = json.dumps(payload, indent=2, sort_keys=True)
    stamped.write_text(text)
    (STATE_DIR / "latest.json").write_text(text)
    return stamped


def collect_named_kb(targets: list[tuple[str, Path]], min_kb: int = 1) -> tuple[list[tuple[str, int]], list[str]]:
    existing = [(label, p) for label, p in targets if p.exists()]
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        kbs = list(pool.map(du_kb, [p for _, p in existing]))
    sized: list[tuple[str, int]] = []
    timed_out: list[str] = []
    for (lbl, _), kb in zip(existing, kbs):
        if kb is None:
            timed_out.append(lbl)
        elif kb >= min_kb:
            sized.append((lbl, kb))
    sized.sort(key=lambda x: x[1], reverse=True)
    return sized, timed_out


def scan_plan_envs() -> tuple[list[tuple[str, int]], list[str]]:
    """Plan session environments, summed per plan (owner.json names the plan). On 2026-12-22
    one plan held most of the lost space here, inside ~/.gearbox-state, which a normal run never walks."""
    root = HOME / ".gearbox-state" / "worktree-venvs"
    targets: list[tuple[str, Path]] = []
    for env in sorted(root.iterdir()) if root.is_dir() else []:
        if env.is_symlink() or not env.is_dir():
            continue
        try:
            plan = Path(json.loads((env / "owner.json").read_text(encoding="utf-8"))["plan_dir"]).name
        except (OSError, ValueError, KeyError, TypeError):
            plan = f"({env.name})" if env.name.endswith("-cache") else "(no owner)"
        targets.append((f"~/.gearbox-state/worktree-venvs: {plan}", env))
    sized, timed_out = collect_named_kb(targets)
    per_plan: dict[str, int] = {}
    for label, kb in sized:
        per_plan[label] = per_plan.get(label, 0) + kb
    rows = sorted(((lbl, kb) for lbl, kb in per_plan.items() if kb >= 102_400), key=lambda x: x[1], reverse=True)
    return rows, sorted(set(timed_out))


def unexplained_line(used_bytes: int, rows_kb: list[int]) -> str:
    used_gb = used_bytes / 1e9
    return (f"NOT EXPLAINED by the rows above: {used_gb - kb_to_gb(sum(rows_kb)):.0f} GB of {used_gb:.0f} GB used."
            " Drill down with --top ~ and --include-protected before you propose cuts.")


def print_kb_rows(title: str, rows: list[tuple[str, int]], prev_map: dict[str, int], timed_out: list[str] | None = None) -> None:
    print(f"\n=== {title} ===")
    if not rows and not timed_out:
        print("  (none above threshold)")
        return
    for label, kb in rows:
        prev_kb = prev_map.get(label)
        delta = "" if prev_kb is None else f" ({kb_to_gb(kb - prev_kb):+.2f} GB)"
        print(f"  {kb_to_gb(kb):6.2f} GB  {label}{delta}")
    for label in timed_out or []:
        print(f"  [unmeasured: du timed out]  {label}")


def print_vm_disks(prev_map: dict[str, int]) -> tuple[list[tuple[str, int]], list[str]]:
    vm_rows, vm_to = collect_named_kb([
        ("~/.colima/_lima/_disks", HOME / ".colima/_lima/_disks"),
        ("Docker.raw", HOME / "Library/Containers/com.docker.docker/Data/vms/0/data/Docker.raw"),
        ("OrbStack data", HOME / "Library/Group Containers/HUAQ24HBR6.dev.orbstack/data"),
        ("~/.lima", HOME / ".lima"),
        ("swap (macOS frees it itself)", Path("/System/Volumes/VM")),
    ])
    print_kb_rows("Containers & VM Disks (never delete raw disk; prune + fstrim)", vm_rows, prev_map, vm_to)
    for row in parse_docker_df(run_cmd(["docker", "system", "df", "--format", "{{json .}}"], timeout=15)):
        print(f"    docker {row['type']:14s} total={row['total']:4s} active={row['active']:3s} size={row['size']:10s} reclaim={row['reclaimable']}")

    colima_kb = du_kb(HOME / ".colima/_lima/_disks/colima/datadisk")
    guest_df = run_cmd(["colima", "ssh", "--", "df", "-B1", "--output=used", "/mnt/lima-colima"], timeout=10) if colima_kb else ""
    if slack := colima_slack_line(colima_kb, guest_df):
        print(f"  {slack}")
    return vm_rows, vm_to


def run_snapshot(save: bool, include_protected: bool) -> int:
    prev = load_previous()
    prev_buckets = prev.get("buckets_kb", {}) if isinstance(prev, dict) else {}
    prev_map = prev_buckets if isinstance(prev_buckets, dict) else {}
    prev_free = prev.get("free_bytes") if isinstance(prev, dict) else None

    du_info = parse_diskutil(run_cmd(["diskutil", "info", "/"]))
    free_b, total_b = du_info.get("free_bytes", 0), du_info.get("total_bytes", 0)
    free_gb = free_b / 1e9
    df_gib = parse_df_avail_gib(run_cmd(["df", "-Pk", "/System/Volumes/Data"]))
    snaps = [ln for ln in run_cmd(["tmutil", "listlocalsnapshots", "/"]).splitlines() if "com.apple." in ln]
    trash_kb = du_kb(HOME / ".Trash") or 0

    print("=== Container & APFS (authoritative: Container Free Space) ===")
    delta_str = format_delta_gb(free_b, prev_free if isinstance(prev_free, int) else None)
    print(f"  Container Free Space:  {free_gb:6.2f} GB ({free_b} B) [{free_level(free_gb)}]{delta_str}")
    if total_b:
        print(f"  Container Total Space: {total_b / 1e9:6.2f} GB  |  df Data Avail: {df_gib:.2f} GiB")
    if history := history_line(free_b):
        print(f"  {history}")
    print(f"  APFS local snapshots:  {len(snaps)}  |  ~/.Trash: {kb_to_gb(trash_kb):.2f} GB")

    vm_rows, vm_to = print_vm_disks(prev_map)
    extra_caches, cache_to = collect_named_kb([
        ("~/.npm/_cacache", HOME / ".npm/_cacache"),
        ("~/.npm/_npx (npm cache clean keeps it)", HOME / ".npm/_npx"),
        ("~/.pnpm-store", HOME / ".pnpm-store"),
        ("~/Library/pnpm", HOME / "Library/pnpm"),
        ("Xcode/DerivedData", HOME / "Library/Developer/Xcode/DerivedData"),
        ("CoreSimulator", HOME / "Library/Developer/CoreSimulator"),
        ("AppSupport/com.docker.install", HOME / "Library/Application Support/com.docker.install"),
    ])
    dot_cache, dc_to = top_children_kb(HOME / ".cache", limit=6)
    lib_caches, lc_to = top_children_kb(HOME / "Library/Caches", limit=8)
    if dc_to:
        cache_to.append("~/.cache")
    if lc_to:
        cache_to.append("~/Library/Caches")
    cache_rows = [
        *(("~/.cache/" + n, kb) for n, kb in dot_cache if kb >= 51_200),
        *(("~/Library/Caches/" + n, kb) for n, kb in lib_caches if kb >= 102_400),
        *extra_caches,
    ]
    cache_rows.sort(key=lambda x: x[1], reverse=True)
    print_kb_rows("Rebuildable & Developer Caches (du = upper bound on APFS)", cache_rows, prev_map, cache_to)
    locks = check_uv_locks()
    if locks:
        print(f"  WARN: live uv lock held on {', '.join(locks)} (uvx MCP active; uv cache prune will wait)")

    wt_rows, unreg_rows, wt_to = scan_worktrees(find_main_repos(REPO_ROOTS))
    print_kb_rows("Git Worktree Roots (use worktree_report.py / /repo-tidy)", wt_rows, prev_map, wt_to)
    if unreg_rows:
        total_unreg_gb = kb_to_gb(sum(kb for _, kb in unreg_rows))
        names = ", ".join(f"{n} ({kb_to_gb(kb):.1f}G)" for n, kb in unreg_rows[:6])
        print(f"  WARN: {len(unreg_rows)} unregistered dir(s) ({total_unreg_gb:.2f} GB, invisible to git worktree list): {names}")

    env_rows, env_to = scan_plan_envs()
    print_kb_rows("Plan Session Environments (`run.py plan`, land and retire-plan remove them)", env_rows, prev_map, env_to)

    temp_rows, temp_largest, temp_to = session_temp.scan(collect_named_kb)
    print_kb_rows("Session Temp Folders (the daily agent janitor removes closed ones after 2 idle days)", temp_rows, prev_map, temp_to)
    session_temp.print_largest(temp_largest)

    scratch_targets = [
        ("[KEEP] AppSupport/Claude/vm_bundles", HOME / "Library/Application Support/Claude/vm_bundles"),
    ]
    if include_protected:
        scratch_targets.extend([
            ("[KEEP] ~/.gearbox-state", HOME / ".gearbox-state"),
            ("[KEEP] ~/.claude/projects", HOME / ".claude/projects"),
            ("[KEEP] ~/.codex", HOME / ".codex"),
            ("[KEEP] ~/Library/Mail", HOME / "Library/Mail"),
        ])
    opt_in, opt_to = collect_named_kb(scratch_targets)
    print_kb_rows("Scratch & Protected Roots (pass --include-protected for ~/.gearbox-state, Mail, transcripts)", opt_in, prev_map, opt_to)

    # ~/.gearbox-state holds the plan environments: do not subtract them twice.
    dyno_measured = any(lbl == "[KEEP] ~/.gearbox-state" for lbl, _ in opt_in)
    explained = [*vm_rows, *cache_rows, *wt_rows, *temp_rows, *opt_in, *([] if dyno_measured else env_rows)]
    if total_b:
        print("\n" + unexplained_line(total_b - free_b, [kb for _, kb in explained]))

    if save:
        raw_buckets = {lbl: kb for lbl, kb in (*vm_rows, *cache_rows, *wt_rows, *env_rows, *temp_rows, *opt_in)}
        buckets_kb = merge_timed_out_buckets(raw_buckets, prev_map, [*vm_to, *cache_to, *wt_to, *env_to, *temp_to, *opt_to])
        saved = save_snapshot({"free_bytes": free_b, "total_bytes": total_b, "buckets_kb": buckets_kb})
        print(f"\nSaved snapshot: {saved}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--save", action="store_true", help="store reading and compare with previous")
    ap.add_argument("--include-protected", action="store_true", help="also walk large KEEP stores (~/.gearbox-state, Mail)")
    ap.add_argument("--top", metavar="DIR", help="drill 1 level into DIR (skips cloud mounts)")
    ap.add_argument("--real", metavar="DIR", nargs="+", help="measure what deleting DIRs together gives back")
    ap.add_argument("--limit", type=int, default=15, help="max rows for --top")
    args = ap.parse_args(argv)
    if args.real:
        return print_real_gain(args.real)
    if args.top:
        target = Path(args.top).expanduser().resolve()
        children, top_to = top_children_kb(target, limit=args.limit)
        rows = [(f"{target}/{name}", kb) for name, kb in children]
        print_kb_rows(f"Top children of {target}", rows, {}, [f"{target}/{name}" for name in top_to])
        for child in sorted(target.iterdir()) if target.is_dir() else []:
            if not child.is_symlink() and skipped_child(target, child):
                print(f"  [not measured: skipped]  {child}")
        return 0
    return run_snapshot(save=args.save, include_protected=args.include_protected)


if __name__ == "__main__":
    raise SystemExit(main())
