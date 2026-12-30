"""Reading what a cirun shard reported: failed test ids from JUnit, and the cleaned, capped log lines (contract section 5)."""
import os
import re
import xml.etree.ElementTree as ET


def junit_failed(path):
    """Sorted unique '<classname>::<name>' for each testcase with a failure or error child; None when unparseable."""
    try:  # ElementTree resolves no external entities; expat >= 2.4 caps entity expansion, so stdlib parsing is safe here
        if path.stat().st_size > 50_000_000:
            return None
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return None
    out = set()
    for tc in root.iter("testcase"):
        if any(c.tag in ("failure", "error") for c in tc):
            out.add(f"{tc.get('classname', '')}::{tc.get('name', '')}")
    return sorted(out)


def junit_passed(d, shards):
    """The number of passed testcases in the shards' reports; None when no report can be read."""
    got = []
    for s in shards:
        try:
            p = os.path.join(d, f"junit-{s['i']}.xml")
            if os.path.getsize(p) <= 50_000_000:
                got.append(sum(1 for tc in ET.parse(p).getroot().iter("testcase") if not any(c.tag in ("failure", "error", "skipped") for c in tc)))
        except (OSError, ET.ParseError):
            pass
    return sum(got) if got else None


def clean_text(s, cap):
    """Log text from a test run is data: printable ASCII and newlines only, at most cap chars."""
    return re.sub(r"[^\x20-\x7e\n]", "?", s)[:cap] if isinstance(s, str) else ""


def _newest(lines, room):
    """The newest lines that fit in room chars, in order."""
    got = []
    for ln in reversed(lines):
        if len(ln) + 1 > room:
            if not got and room > 1:  # one line longer than the room: its start
                got.append(ln[:room - 1])
            break
        got.append(ln)
        room -= len(ln) + 1
    return got[::-1]


def fit_lines(text, cap, cuts=None):
    """At most cap chars, cut by the shard's own three parts (GATE_RESULT lines, failure lines, last lines of the output) with the
    same budgets (1/4, 1/2, the rest), each part keeping its NEWEST lines. cuts = the two line counts where the parts end;
    when they are missing or wrong, the leading GATE_RESULT lines are one part and the rest another."""
    lines = text.split("\n")
    if not (isinstance(cuts, list) and len(cuts) == 2 and all(type(c) is int for c in cuts) and 0 <= cuts[0] <= cuts[1] <= len(lines)):
        k = 0
        while k < len(lines) and lines[k].startswith("GATE_RESULT="):
            k += 1
        cuts = [k, len(lines)]
    head = _newest(lines[:cuts[0]], cap // 4)
    mid = _newest(lines[cuts[0]:cuts[1]], cap // 2)
    last = _newest(lines[cuts[1]:], cap - len("\n".join(head + mid)) - 2)
    return "\n".join(head + mid + last)[:cap]


def shard_log(shards):
    """The (failed ids, excerpt) the shards kept from their own output, cleaned and capped again here: the artifact is not trusted.
    Each shard with an excerpt gets an equal share of the 4000 chars, prefix included."""
    ids = {clean_text(x, 300) for s in shards for x in (s.get("failed") if isinstance(s.get("failed"), list) else [])[:200]}
    got = [s for s in shards if s.get("excerpt")]
    share = (4000 - max(len(got) - 1, 0)) // max(len(got), 1)
    parts = []
    for s in got:
        prefix = f"shard {s.get('i')}:\n"
        parts.append(prefix + fit_lines(clean_text(s.get("excerpt"), 100_000), max(share - len(prefix), 0), s.get("cuts")))
    return sorted(i for i in ids if i.strip()), "\n".join(parts)[:4000]


def ids_incomplete(shard):
    """True when the failed ids of a red shard are not all of its failures: it names none (a crash, a red lint), its list is
    full (200), or pytest stopped early (a collection error, too many crashed workers). Land repeats only the named tests
    when every red shard names all of them, so a wrong "complete" would pass tests that never ran."""
    named = shard.get("failed") if isinstance(shard.get("failed"), list) else []
    return not shard_log([shard])[0] or len(named) >= 200 or "Interrupted:" in str(shard.get("excerpt") or "")


def retry_lookup(lookup, sleep, fail_cls):
    """Poll lookup up to 12 times (60 s) until the run appears; lookup does its own retries on a GitHub error."""
    for _ in range(12):
        if (r := lookup()):
            return r
        sleep(5)
    raise fail_cls(75, "dispatch_lost", "no run for our branch and sha 60 s after dispatch")


def retry_download(download, sleep, fail_cls):
    """Retry gh run download up to 3 times before raising no_result."""
    for i in range(3):
        cp = download()
        if cp.returncode == 0:
            return
        if i < 2:
            sleep(5)
    raise fail_cls(75, "no_result", "artifact cirun-result missing: " + (cp.stderr or "").strip()[-200:])
