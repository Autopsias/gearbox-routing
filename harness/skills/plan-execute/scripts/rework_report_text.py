"""The shape and the printed lines of rework_report's numbers."""
NOT_MEASURED = "not measured"
PLACES = {"end": "at the end of a plan", "later": "before a later session",
          "open": "plan not closed, so not known if at its end", "nolog": "plan without a run log"}


def remote_out(n):
    out = {k: n[k] for k in ("runs", "classified", "outside", "repeated", "repeat_unknown")}
    if not n["classified"]:
        out["outside"] = NOT_MEASURED
    if n["outside"] == n["repeat_unknown"]:         # also when nothing was outside
        out["repeated"] = NOT_MEASURED
    return out


def notes_out(n):
    """A count with nothing to count from is ``not measured``."""
    if not n["gates"]:
        return NOT_MEASURED
    keys = ("gates", "noted", "unnoted", "note_unknown", "main", "other", "both", "repeat_noted",
            "repeat_noted_unknown", "repeat_unnoted", "repeat_unnoted_unknown", "noted_tests",
            "passed_without_merge", "no_next_attempt", "next_unknown")
    out = {k: n[k] for k in keys}
    for kind in ("noted", "unnoted"):
        if n[kind] == n[f"repeat_{kind}_unknown"]:  # also when there is no such gate
            out[f"repeat_{kind}"] = NOT_MEASURED
    if not n["main"] + n["other"] + n["both"]:      # no note, or none that records its reason
        out.update(dict.fromkeys(("main", "other", "both"), NOT_MEASURED))
    if n["noted_tests"] == n["no_next_attempt"] + n["next_unknown"]:
        out["passed_without_merge"] = NOT_MEASURED
    return out


def merges_out(n):
    if not n["merges"]:
        return NOT_MEASURED
    out = {k: n[k] for k in ("merges", "errors", "conflicted", "named", "not_named", "named_unknown")}
    if n["errors"] == n["merges"]:
        out["conflicted"] = NOT_MEASURED
    if n["named_unknown"] == n["conflicted"]:       # also when nothing conflicted
        out["named"] = out["not_named"] = NOT_MEASURED
    return out


def text(data):
    tail = f"(errors {len(data['errors'])}, skipped {sum(data['skipped'].values())})"
    lines = [f"Period {data['since'][:10]} to {data['until'][:16]}, {data['plans_read']} plans with a run log."]
    r = data["remote_rule"]
    lines.append("Same rule in both periods, failed remote test runs of sessions: " + (
        r if r == NOT_MEASURED else
        f"{r['runs']}; with a readable manifest {r['classified']}; of those, with a test outside the plan's touches "
        f"{r['outside']}; of those, the same test failed again in the session {r['repeated']}, "
        f"not known {r['repeat_unknown']}") + f" {tail}")
    n = data["notes"]
    if n == NOT_MEASURED:
        lines.append(f"Notes (from the stricter records): {NOT_MEASURED} {tail}")
    else:
        lines += [
            f"Failed test gates of sessions: {n['gates']}; with a note {n['noted']}, not known "
            f"{n['note_unknown']}; why: newer commit on main {n['main']}, another plan {n['other']}, both "
            f"{n['both']} {tail}",
            f"Same test failed again in the session: with a note {n['repeat_noted']} of {n['noted']} (not known "
            f"{n['repeat_noted_unknown']}), without {n['repeat_unnoted']} of {n['unnoted']} (not known "
            f"{n['repeat_unnoted_unknown']}) {tail}",
            f"Noted tests that passed at the next attempt with no merge of main: {n['passed_without_merge']} of "
            f"{n['noted_tests']}; no next attempt {n['no_next_attempt']}, not known {n['next_unknown']} {tail}"]
    for place, label in PLACES.items():
        m = data["merges"] if data["merges"] == NOT_MEASURED else data["merges"][place]
        if m == NOT_MEASURED:
            lines.append(f"Merges of main, {label}: {NOT_MEASURED} {tail}")
            continue
        named = (NOT_MEASURED if m["named"] == NOT_MEASURED else
                 f"{m['named']}, not named {m['not_named']}, not known {m['named_unknown']}")
        lines.append(f"Merges of main, {label}: {m['merges']}; conflicted in code {m['conflicted']}; "
                     f"named by an earlier main_conflict: {named}; comparisons that failed {m['errors']} {tail}")
    lines += [f"skipped: {k}: {v}" for k, v in data["skipped"].items()]
    lines += [f"error: {e}" for e in data["errors"]]
    return "\n".join(lines)
