#!/usr/bin/env python3
"""Read-only snapshot of what uses CPU and memory on this Mac. It changes nothing.

Prints the system signals with a level, then memory and CPU by owner. It never
prints a command line: an argv can hold a token.

    load_snapshot.py                 # signals + owners
    load_snapshot.py --save          # also store it, and compare with the last one
    load_snapshot.py --owner Chrome  # the biggest processes inside one owner
    load_snapshot.py --scripts 55    # CPU time per script under the agent sessions, for 55 s
"""
from __future__ import annotations

import argparse
import collections
import ctypes
import json
import re
import subprocess
import sys
import time
from pathlib import Path

STATE_DIR = Path.home() / ".machine-governor" / "load-audit"
Proc = collections.namedtuple("Proc", "ppid cpu mb name")

# shortcut: cut lines come from one 24 GB Mac (see references/causes.md),
# re-set them when a second machine gives different evidence.
CUTS = {  # name: (WARN above, HIGH above)
    "pressure_level": (1, 2),
    "swap_used_per_ram": (0.25, 0.5),
    "footprint_per_ram": (1.5, 2.0),
    "compress_mb_s": (100, 500),
    "swapin_mb_s": (10, 100),
    "load_per_p_core": (1.0, 2.0),
    "daemon_gb": (2.0, 5.0),
    "orphan_helpers": (0, 20),
}
# Daemons that grow or burn CPU because of a client. The client is the cause.
DOWNSTREAM = ("fseventsd", "mds_stores", "mds", "WindowServer")
ALIASES = (  # (prefix of the top ancestor's name, owner label)
    ("com.apple.Virtua", "Virtual machine (Colima/Docker/other)"),
    ("wdav", "Microsoft Defender"),
    ("epsext", "Microsoft Defender"),
    ("mds", "Spotlight"),
    ("mdworker", "Spotlight"),
    ("corespotlightd", "Spotlight"),
)
SESSION_RE = re.compile(r"^(claude|codex|\d+\.\d+\.\d+)$")  # the claude CLI shows as its version
HELPER_RE = re.compile(r"app-server-broker|mcp", re.I)
HELPER_NAMES = ("node", "python", "Python", "bun", "uv", "npm", "deno")


def run(cmd: list[str], timeout: int = 60) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def to_mb(text: str) -> float:
    m = re.match(r"([\d.]+)([BKMG])", text.rstrip("+-"))
    if not m:
        return 0.0
    return float(m.group(1)) * {"B": 1 / 1048576, "K": 1 / 1024, "M": 1, "G": 1024}[m.group(2)]


def parse_top(out: str) -> dict[int, Proc]:
    """Rows of the LAST sample of `top -l N -stats pid,ppid,cpu,mem,command`."""
    rows: dict[int, Proc] = {}
    for line in out.splitlines():
        if line.startswith("PID"):
            rows = {}  # a new sample starts: only the last one has a real CPU value
            continue
        p = line.split(None, 4)
        if len(p) == 5 and p[0].isdigit() and p[1].isdigit():
            try:
                rows[int(p[0])] = Proc(int(p[1]), float(p[2]), to_mb(p[3]), p[4].strip())
            except ValueError:
                print("load_snapshot top: skipped an unreadable row", file=sys.stderr)
                continue
        elif p and p[0].isdigit():
            print("load_snapshot cut: skipped an unreadable row", file=sys.stderr)
    return rows


def parse_vm_stat(out: str) -> dict[str, int]:
    stats: dict[str, int] = {}
    m = re.search(r"page size of (\d+) bytes", out)
    stats["page_size"] = int(m.group(1)) if m else 16384
    for line in out.splitlines():
        key, _, val = line.partition(":")
        val = val.strip().rstrip(".")
        if val.isdigit():
            stats[key.strip().strip('"').lower()] = int(val)
    return stats


def web_page_app(pid: int) -> int:
    """The app that a WebKit process works for. Its parent is always launchd, so ppid cannot tell."""
    try:
        return ctypes.CDLL(None).responsibility_get_pid_responsible_for_pid(pid)
    except (AttributeError, OSError):  # not a documented call: fall back to the old label
        return 1


def link_web_pages(procs: dict[int, Proc], app_of=web_page_app) -> None:
    for pid, p in procs.items():
        if p.ppid == 1 and p.name.startswith("com.apple.WebKit"):
            app = app_of(pid)
            if app in procs and app != pid:
                procs[pid] = p._replace(ppid=app)


def chain(pid: int, procs: dict[int, Proc]) -> list[int]:
    out: list[int] = []
    while pid in procs and pid > 1 and pid not in out:
        out.append(pid)
        pid = procs[pid].ppid
    return out


def owner(pid: int, procs: dict[int, Proc], argv: dict[int, str]) -> str:
    """Who a process belongs to: the agent session, runner or app at the top of its tree."""
    line = chain(pid, procs)
    if not line:  # pid 0 and pid 1 (kernel_task, launchd) have no tree
        return procs[pid].name
    cmds = [argv.get(q, "") for q in line]
    if any("app-server-broker" in c for c in cmds):
        return "Codex broker tree"
    if any(SESSION_RE.match(procs[q].name) for q in line):
        return "Agent CLI sessions (+ their MCP servers)"
    if any("Runner.Listener" in c or "Runner.Worker" in c for c in cmds):
        return "GitHub Actions runner"
    # The app nearest to launchd owns the tree.
    apps = [m.group(1) for c in reversed(cmds) if (m := re.search(r"/([^/]+)\.app/", c))]
    if apps:
        return apps[0]
    top = procs[line[-1]].name
    return next((label for prefix, label in ALIASES if top.startswith(prefix)), top)


def level(name: str, value: float) -> str:
    warn, high = CUTS[name]
    return "HIGH" if value > high else "WARN" if value > warn else "ok"


def sysctl(key: str) -> str:
    return run(["sysctl", "-n", key]).strip()


def collect(interval: int = 3) -> dict:
    """One measurement. `top` takes two samples so the CPU column is real."""
    vm0, t0 = parse_vm_stat(run(["vm_stat"])), time.time()
    top = run(["top", "-l", "2", "-s", str(interval), "-n", "5000", "-o", "mem",
               "-stats", "pid,ppid,cpu,mem,command"])
    vm1, dt = parse_vm_stat(run(["vm_stat"])), max(time.time() - t0, 0.1)
    procs = parse_top(top)
    link_web_pages(procs)
    argv = {}
    for line in run(["ps", "-axo", "pid=,command="]).splitlines():
        a = line.strip().split(None, 1)
        if len(a) == 2 and a[0].isdigit():
            argv[int(a[0])] = a[1]
    etime = dict(r.split() for r in run(["ps", "-axo", "pid=,etime="]).splitlines() if len(r.split()) == 2)

    page_mb = vm1["page_size"] / 1048576

    def rate(key: str) -> float:
        return (vm1.get(key, 0) - vm0.get(key, 0)) * page_mb / dt

    ram_gb = int(sysctl("hw.memsize") or 0) / 2**30 or 1.0
    p_cores = int(sysctl("hw.perflevel0.logicalcpu") or sysctl("hw.ncpu") or 1)
    swap = re.search(r"used = ([\d.]+)M", sysctl("vm.swapusage"))
    boot = re.search(r"sec = (\d+)", sysctl("kern.boottime"))
    load1 = float((sysctl("vm.loadavg").strip("{} ").split() or ["0"])[0])

    owners: dict[str, list[float]] = collections.defaultdict(lambda: [0.0, 0.0, 0])
    sessions: dict[int, list[float]] = collections.defaultdict(lambda: [0.0, 0])
    orphans = [0.0, 0]
    for pid, p in procs.items():
        o = owners[owner(pid, procs, argv)]
        o[0] += p.mb
        o[1] += p.cpu
        o[2] += 1
        tops = [q for q in chain(pid, procs) if SESSION_RE.match(procs[q].name)]
        if tops:
            sessions[tops[-1]][0] += p.mb
            sessions[tops[-1]][1] += 1
        if p.ppid == 1 and p.name.startswith(HELPER_NAMES) and HELPER_RE.search(argv.get(pid, "")):
            orphans[0] += p.mb
            orphans[1] += 1

    return {
        "when": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "ram_gb": round(ram_gb, 1),
        "p_cores": p_cores,
        "e_cores": int(sysctl("hw.perflevel1.logicalcpu") or 0),
        "uptime_days": round((time.time() - int(boot.group(1))) / 86400, 1) if boot else 0,
        "pressure_level": int(sysctl("kern.memorystatus_vm_pressure_level") or 0),
        "swap_used_gb": round(float(swap.group(1)) / 1024, 1) if swap else 0.0,
        "footprint_gb": round(sum(p.mb for p in procs.values()) / 1024, 1),
        "compressor_stored_gb": round(vm1.get("pages stored in compressor", 0) * page_mb / 1024, 1),
        "compressor_holds_gb": round(vm1.get("pages occupied by compressor", 0) * page_mb / 1024, 1),
        "compress_mb_s": round(rate("compressions") + rate("decompressions")),
        "swapin_mb_s": round(rate("swapins"), 1),
        "load1": load1,
        "owners": {k: [round(v[0] / 1024, 2), round(v[1]), v[2]] for k, v in owners.items()},
        "sessions": [[pid, round(v[0] / 1024, 2), v[1], etime.get(str(pid), "?")]
                     for pid, v in sorted(sessions.items(), key=lambda x: -x[1][0])],
        "orphan_helpers": [round(orphans[0] / 1024, 2), orphans[1]],
        "daemons": {p.name: [round(p.mb / 1024, 2), round(p.cpu)] for p in procs.values()
                    if p.name in DOWNSTREAM + ("kernel_task",)},
        "top_cpu": [[p.name, round(p.cpu), owner(pid, procs, argv)]
                    for pid, p in sorted(procs.items(), key=lambda x: -x[1].cpu)[:8]],
        "_procs": procs, "_argv": argv, "_etime": etime,
    }


def signals(s: dict) -> list[tuple[str, str, str]]:
    """(level, signal, value) rows. The cut lines are heuristics, see CUTS."""
    ram = s["ram_gb"]
    rows = [
        (level("pressure_level", s["pressure_level"]), "memory pressure level",
         f"{s['pressure_level']} (1 normal, 2 warn, 4 critical)"),
        (level("footprint_per_ram", s["footprint_gb"] / ram), "process footprint",
         f"{s['footprint_gb']} GB on {ram} GB RAM ({s['footprint_gb'] / ram:.1f}x)"),
        (level("swap_used_per_ram", s["swap_used_gb"] / ram), "swap used", f"{s['swap_used_gb']} GB"),
        (level("compress_mb_s", s["compress_mb_s"]), "compress + decompress rate",
         f"{s['compress_mb_s']} MB/s (compressor stores {s['compressor_stored_gb']} GB "
         f"in {s['compressor_holds_gb']} GB)"),
        (level("swapin_mb_s", s["swapin_mb_s"]), "swap-in rate", f"{s['swapin_mb_s']} MB/s"),
        (level("load_per_p_core", s["load1"] / s["p_cores"]), "load average (1 min)",
         f"{s['load1']} on {s['p_cores']} performance + {s['e_cores']} efficiency cores"),
        (level("orphan_helpers", s["orphan_helpers"][1]), "agent helpers with no parent",
         f"{s['orphan_helpers'][1]} processes, {s['orphan_helpers'][0]} GB"),
    ]
    for name, (gb, cpu) in sorted(s["daemons"].items()):
        if name == "kernel_task":
            rows.append(("WARN" if cpu > 50 else "ok", "kernel_task CPU",
                         f"{cpu}% (the cost of compression, not a cause)"))
        else:
            lv = max(level("daemon_gb", gb), "WARN" if cpu > 50 else "ok", key=("ok", "WARN", "HIGH").index)
            rows.append((lv, f"{name} (find its client)", f"{gb} GB, {cpu}% CPU"))
    rows.append(("ok", "uptime", f"{s['uptime_days']} days"))
    return rows


def shown_owners(owners: dict) -> list:
    """The 16 largest by memory, plus any smaller one that keeps half a core or more busy."""
    ranked = sorted(owners.items(), key=lambda x: -x[1][0])
    return ranked[:16] + [r for r in ranked[16:] if r[1][1] >= 50]


def render(s: dict, prev: dict | None) -> str:
    out = [f"snapshot {s['when']}" + (f"   (compared with {prev['when']})" if prev else ""), ""]
    out += [f"{lv:<5} {name:<32} {value}" for lv, name, value in signals(s)]
    out += ["", "memory and CPU by owner:", f"{'GB':>7} {'change':>7} {'CPU%':>5} {'procs':>5}  owner"]
    for name, (gb, cpu, n) in shown_owners(s["owners"]):
        before = prev["owners"].get(name, [0])[0] if prev else None
        delta = f"{gb - before:+.1f}" if before is not None else ""
        out.append(f"{gb:7.1f} {delta:>7} {cpu:5.0f} {n:5d}  {name}")
    out += ["", "top CPU now:"] + [f"{cpu:5d}%  {name}  [{o}]" for name, cpu, o in s["top_cpu"]]
    if s["sessions"]:
        total, labels = sum(r[1] for r in s["sessions"]), session_labels(Path.home())
        out += ["", f"agent CLI sessions: {len(s['sessions'])}, {total:.1f} GB with their helpers"]
        out += [f"{gb:7.2f} GB {n:4d} procs  pid {pid}  age {age}  {labels.get(pid, '')}".rstrip() for pid, gb, n, age in s["sessions"][:12]]
    return "\n".join(out)


def script_name(cmd: str) -> str:
    """File name of the script a command line runs. Never the rest: an argument can hold a token."""
    return next((w.rsplit("/", 1)[-1] for w in cmd.split()[:6] if re.search(r"\.(py|sh|mjs|js)$", w)), "")


def render_owner(s: dict, want: str) -> str:
    procs, argv, etime = s["_procs"], s["_argv"], s["_etime"]
    rows = [(p.mb, pid, p) for pid, p in procs.items() if want.lower() in owner(pid, procs, argv).lower()]
    out = [f"{len(rows)} processes whose owner matches '{want}', {sum(r[0] for r in rows) / 1024:.1f} GB", ""]
    for mb, pid, p in sorted(rows, reverse=True)[:20]:
        # Only the Chromium/Electron process type is shown from argv: it is never a secret.
        kind = " ".join(re.findall(r"--(?:type|utility-sub-type)=([\w.-]+)", argv.get(pid, "")))
        script = next((w for q in chain(pid, procs) if (w := script_name(argv.get(q, "")))), "")
        by = f"[{script}]" if script else ""
        out.append(f"{mb:8.0f} MB {p.cpu:5.0f}%  pid {pid:<6} age {etime.get(str(pid), '?'):>12}  {p.name}  {kind} {by}".rstrip())
    return "\n".join(out)


def session_labels(home: Path) -> dict[int, str]:
    """pid -> name and state, from the status files of Claude Code (each Orca profile has its own folder)."""
    orca = home / "Library" / "Application Support" / "orca" / "claude-profiles"
    labels = {}
    for path in [*home.glob(".claude/sessions/*.json"), *orca.glob("*/home/sessions/*.json")]:
        try:
            d = json.loads(path.read_text(encoding="utf-8"))
            hours = (time.time() - d["statusUpdatedAt"] / 1000) / 3600
            labels[int(d["pid"])] = f"{d.get('name') or 'unnamed'}, {d.get('status')} for {hours:.1f} h"
        except (OSError, ValueError, KeyError, TypeError):
            print("load_snapshot session: skipped an unreadable row", file=sys.stderr)
            continue
    return labels


def session_scripts(ps_text: str) -> dict[str, tuple[str, str, float]]:
    """pid -> (script or program name, pid of its agent session, CPU seconds so far)."""
    rows = {f[0]: f[1:] for f in (line.split(None, 3) for line in ps_text.splitlines()) if len(f) == 4}
    out = {}
    for pid, (ppid, used, cmd) in rows.items():
        words = [w.rsplit("/", 1)[-1] for w in cmd.split()[:6]]
        seen, session = {pid}, None
        while ppid in rows and ppid not in seen:
            if SESSION_RE.match(rows[ppid][2].split()[0].rsplit("/", 1)[-1]):
                session = ppid
            seen.add(ppid)
            ppid = rows[ppid][0]
        if session:
            cpu = 0.0
            for part in re.split("[:-]", used):
                cpu = cpu * 60 + float(part)
            out[pid] = (next((w for w in words if re.search(r"\.(py|sh|mjs|js)$", w)), words[0]), session, cpu)
    return out


def tally_scripts(samples: list[dict]) -> list[tuple[float, int, int, str]]:
    """(CPU seconds inside the window, runs, sessions, name), largest first."""
    before = samples[0] if samples else {}
    last = {(pid, row[0]): row for sample in samples for pid, row in sample.items()}
    total: dict[str, list] = collections.defaultdict(lambda: [0.0, 0, set()])
    for (pid, name), (_, session, cpu) in last.items():
        old = before.get(pid)
        t = total[name]
        t[0] += cpu - (old[2] if old and old[0] == name else 0.0)
        t[1] += 1
        t[2].add(session)
    return sorted(((round(c, 1), n, len(ss), name) for name, (c, n, ss) in total.items()), reverse=True)


def render_scripts(seconds: float) -> str:
    samples, end = [], time.time() + seconds
    while time.time() < end:
        samples.append(session_scripts(run(["ps", "-Awwo", "pid=,ppid=,time=,command="])))
        time.sleep(0.5)
    out = [f"CPU time per script under the agent sessions in {seconds:.0f} s (a run under 0.5 s can be missed)", "",
           f"{'CPU s':>7} {'runs':>5} {'sessions':>8}  script"]
    return "\n".join(out + [f"{c:7.1f} {n:5d} {ss:8d}  {name}" for c, n, ss, name in tally_scripts(samples)[:15]])


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--save", action="store_true", help=f"store the snapshot in {STATE_DIR}")
    ap.add_argument("--owner", help="list the biggest processes inside one owner")
    ap.add_argument("--scripts", type=float, metavar="SECONDS",
                    help="total the CPU time per script under the agent sessions")
    args = ap.parse_args()
    if args.scripts:
        print(render_scripts(args.scripts))
        return
    s = collect()
    if args.owner:
        print(render_owner(s, args.owner))
        return
    saved = sorted(STATE_DIR.glob("*.json")) if STATE_DIR.is_dir() else []
    prev = json.loads(saved[-1].read_text()) if saved else None
    print(render(s, prev))
    if args.save:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        path = STATE_DIR / f"{s['when'].replace(':', '')}.json"
        path.write_text(  # single-writer: each run writes its own file, named by its time
            json.dumps({k: v for k, v in s.items() if not k.startswith("_")}))
        print(f"\nsaved {path}")


if __name__ == "__main__":
    main()
