#!/usr/bin/env bash
# A guided run of one spec-builder mode against a simulated owner (contract 5.7, 9).
# usage: run_guided.sh <mode> <out-dir> [--sheet <file>] [--intent create|update|validate]
#          [--path freeform|coaching|fast] [--seed-dir <dir>]
#          [--stop-after <n>] [--max-turns <n>] [--timeout <seconds>]
#   (a third positional argument, <mode> <owner-sheet> <out-dir>, names the sheet instead of --sheet)
# Two sessions: the skill (coaching path) and an owner who answers only from the sheet, in short plain
# answers, "I don't know" for any fact the sheet lacks. Both use --safe-mode; the second turn on resumes
# the session (--session-id first, --resume after; probe P5).
# The out-dir is the endeavour folder E: the skill reads documents already there and writes inside it only
# (write grant Write/Edit on the absolute path, leading double slash; none for --intent validate, which
# writes nothing). create needs a fresh or emptied folder. The transcript goes beside the documents as
# E/transcript.md; the run state is E/guided-state.json. A second start on a folder that holds state
# resumes both sessions (the intent is saved in the state; a resume cannot change it; a finished run is archived under finished-runs/ when update or validate starts again), adds one "<!-- resume -->" line and keeps the turn numbers going. At every stop
# the log is saved as E/log-at-stop.md (a stop by --stop-after or the turn limit), the base for check_doc.py --log-base.
set -euo pipefail
exec python3 - "$0" "$@" <<'PY'
import argparse, atexit, datetime, json, os, pathlib, re, shutil, subprocess, sys, uuid

me = pathlib.Path(sys.argv[1]).resolve()
root = me.parents[3]
ap = argparse.ArgumentParser(prog="run_guided.sh")
ap.add_argument("mode"); ap.add_argument("rest", nargs="+")
ap.add_argument("--sheet", "--owner-sheet", dest="sheet")
ap.add_argument("--intent", default=None, choices=["create", "update", "validate"])
ap.add_argument("--path", default=None, choices=["freeform", "coaching", "fast"])
ap.add_argument("--seed-dir", default=None)
ap.add_argument("--stop-after", type=int, default=0); ap.add_argument("--max-turns", type=int, default=30)
ap.add_argument("--timeout", type=int, default=1800)
a = ap.parse_args(sys.argv[2:])
if len(a.rest) > 2: ap.error("too many arguments")
out_arg = a.rest[-1]
if len(a.rest) == 2: a.sheet = a.sheet or a.rest[0]
seed = None
if a.seed_dir:
    if a.intent not in (None, "create"):
        sys.exit("--seed-dir is only allowed with --intent create")
    seed = pathlib.Path(a.seed_dir)
    if not seed.is_dir(): sys.exit(f"no seed dir {seed}")
    seed = seed.resolve()
    out_check = pathlib.Path(out_arg).resolve()
    if seed == out_check or seed in out_check.parents or out_check in seed.parents:
        sys.exit("seed-dir and out-dir must not be equal or nested inside each other")
    if out_check.exists() and any(out_check.iterdir()):
        sys.exit(f"--seed-dir requires an empty out-dir; {out_check} is not empty")
fx = root / "skills/spec-builder/fixtures"
if a.sheet:
    sheet = pathlib.Path(a.sheet)
    if not sheet.is_file() and not sheet.is_absolute() and (root / sheet).is_file(): sheet = root / sheet
else:
    cands = [fx / f"owner-{a.mode}.md"]
    if seed:
        cands += [seed / f"owner-{a.mode}.md", seed / "owner.md"]
        if "-" in a.mode: cands.append(fx / f"owner-{a.mode.split('-', 1)[0]}.md")
    sheet = next((c for c in cands if c.is_file()), cands[0])
if not sheet.is_file(): sys.exit(f"no owner sheet {sheet}")
out = pathlib.Path(out_arg)
out.mkdir(parents=True, exist_ok=True); out = out.resolve(); state_f = out / "guided-state.json"
lock = out / ".guided-lock"  # taken first: every decision below (resume or fresh) is made while holding it
try: lock.mkdir()
except FileExistsError: sys.exit(f"another run holds {lock}; remove it only if none is running")
atexit.register(lambda: lock.rmdir())
tr = out / "transcript.md"

def put(p, text):  # a stop in the middle of a save leaves the last whole file: write a sibling, then replace
    tmp = p.with_name(p.name + ".tmp"); tmp.write_text(text); os.replace(tmp, p)
st = json.loads(state_f.read_text()) if state_f.is_file() else None
if st and st["done"]:  # a finished run is finished: its documents may be updated or validated; create needs a fresh folder
    if a.intent in (None, "create"): sys.exit(f"{out} holds a finished run: create needs a fresh or emptied folder")
    stamp = os.environ.get("GUIDED_STAMP") or datetime.datetime.now().strftime("%Y%m%d-%H%M%S")  # GUIDED_STAMP: a test hook
    old = out / "finished-runs" / stamp
    for k in range(2, 1000):  # two restarts in one second must not meet
        if not old.exists(): break
        old = out / "finished-runs" / f"{stamp}-{k}"
    old.mkdir(parents=True)
    state_f.rename(old / state_f.name)
    if tr.is_file(): tr.rename(old / tr.name)
    st = None
if st and a.intent not in (None, st["intent"]): sys.exit(f"the saved run has intent {st['intent']}; a resume cannot change it")
if st and st["mode"] != a.mode: sys.exit(f"the saved run is mode {st['mode']}")
resume = st is not None and st["turn"] > 0  # no full turn yet: nothing to resume, start the sessions again
if st is None and a.intent in (None, "create") and any(p.name != ".guided-lock" for p in out.iterdir()):
    sys.exit(f"out-dir {out} is not empty: create needs a fresh or emptied folder")
if st is None and seed:
    shutil.copytree(seed, out, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns(".guided-lock", ".owner-cwd", "guided-state.json", "transcript.md", "log-at-stop.md", "finished-runs"))
    for dp, _, fns in os.walk(out):
        os.chmod(dp, os.stat(dp).st_mode | 0o700)
        for fn in fns:
            fp = os.path.join(dp, fn)
            if not os.path.islink(fp):
                os.chmod(fp, os.stat(fp).st_mode | 0o200)
scratch = out / ".owner-cwd"; scratch.mkdir(exist_ok=True)  # the owner runs here: no skill files to find
deadline = datetime.datetime.now().timestamp() + a.timeout
cost = 0.0

def call(prompt, sid, first, cwd, tools):
    global cost
    left = int(deadline - datetime.datetime.now().timestamp())
    if left <= 0: sys.exit("timeout before the run could finish")
    cmd = ["claude", "-p", prompt, "--session-id" if first else "--resume", sid, "--model", "sonnet", "--safe-mode",
           "--output-format", "json", "--max-budget-usd", "1", "--permission-mode", "dontAsk"] + (["--allowedTools"] + tools if tools else [])
    try:
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=left)
    except subprocess.TimeoutExpired:
        sys.exit("timeout: the run did not finish; the turn in flight is lost, the state is as of the last full turn")
    try: j = json.loads(r.stdout)
    except ValueError: sys.exit(f"claude gave no JSON (exit {r.returncode}): {r.stderr[:300]}")
    if j.get("is_error") or not j.get("result", "").strip(): sys.exit(f"claude failed: {(j.get('result') or str(j))[:400]}")
    cost += j.get("total_cost_usd", 0) or 0
    return j["result"].strip()

intent = st["intent"] if st else (a.intent or "create")  # the grant below comes from the saved intent only
path = st.get("path", "freeform") if st else (a.path or "freeform")
grant = ["Read"] + ([] if intent == "validate" else [f"Write(/{out}/**)", f"Edit(/{out}/**)"])
sheet_text = sheet.read_text()
owner_rules = f"""You play the owner of a project in a test. A skill interviews you. Answer ONLY from the fact sheet below.
- Short, plain answers: one or two sentences, in your own words, as a busy non-technical person.
- Answer only what was asked. Volunteer no fact you were not asked for.
- If the sheet does not hold the fact, answer exactly: I don't know
- Never suggest, coach, correct or say what the interviewer forgot. You are not a helper.
- When the interviewer shows proposed lines for you to accept, take them as the sheet's group answer rule says; never judge them on your own.
- Reply with the words you say to the interviewer and nothing else.

FACT SHEET
{sheet_text}
"""
sys.path.insert(0, str(me.parent))
from check_doc_parse import _fence_step, asks_in, fm_str, frontmatter

def _strip_fences(text):
    fence, out = None, []
    for ln in text.split("\n"):
        nxt = _fence_step(fence, ln)
        if not fence and not nxt: out.append(ln)
        fence = nxt
    return "\n".join(out)

def _doc_snap():
    snaps = {}
    spec_dir = out / "docs" / "spec"
    if spec_dir.is_dir():
        for p in spec_dir.rglob("*.md"):
            if p.name != "log.md": snaps[p] = p.read_bytes()
    v = out / "VISION.md"
    if v.is_file(): snaps[v] = v.read_bytes()
    return snaps

def _is_done(reply_text, turn_n, base_snap):
    if asks_in(reply_text): return False
    if turn_n > 1: return True
    plain = _strip_fences(reply_text)
    if re.search(r"(?m)^STATUS:\s*(complete|partial|blocked)\s*$", plain): return True
    if re.search(r"(?m)^Progress:.*·\s*close\b", plain): return True
    for p, data in _doc_snap().items():
        if base_snap.get(p) != data:
            fm, _ = frontmatter(data.decode("utf-8", errors="replace"))
            if fm_str(fm, "status") == "final": return True
    return False

initial_docs = _doc_snap()

if resume:
    txt = tr.read_text()
    if st.get("tr_len") is not None: txt = txt[:st["tr_len"]]  # a retry cuts back to here: the marker must sit before the cut
    put(tr, txt + "<!-- resume -->\n")
    if st.get("tr_len") is not None: st["tr_len"] = len(txt) + len("<!-- resume -->\n"); put(state_f, json.dumps(st))
else:  # fresh, or a first turn that never finished: state and transcript exist before the first call
    prev = st; prev_owner_sid = (st or {}).get("owner_sid")
    st = dict(mode=a.mode, intent=intent, path=path, skill_sid=str(uuid.uuid4()), owner_sid=str(uuid.uuid4()), turn=0, pending=None, done=False,
              owner_msg=(st or {}).get("owner_msg"))  # a retried first turn keeps the owner's words already said
    if st["owner_msg"]: st["owner_sid"] = prev_owner_sid  # ...and the owner session that said them
    if (prev or {}).get("reply") is not None:  # a saved reply: the skill call finished, so keep its session and reply, never replay it
        st["skill_sid"], st["reply"] = prev["skill_sid"], prev["reply"]
    put(tr, f"<!-- transcript · mode: {a.mode} · path: {path} · intent: {intent} · owner: {sheet.name} · {datetime.date.today()} -->\n")
    put(state_f, json.dumps(st))

def save_log():
    lg = out / "docs/spec/log.md"
    (out / "log-at-stop.md").write_text(lg.read_text() if lg.is_file() else "")

resumed_now = resume
while True:
    n = st["turn"] + 1
    if n > a.max_turns:  # checked before each call, so a resume cannot run past the limit
        save_log(); sys.exit(f"turn limit {a.max_turns} reached")
    if st.get("owner_msg"):  # a failed skill call is retried with the owner's words already said: never ask the owner twice
        msg = st["owner_msg"]
    elif st["pending"] is None:  # the owner's first message
        first = f"{owner_rules}\nThe interviewer has not spoken yet. Write your opening message: say you want a {a.mode} document, state the intent ({intent}) in plain words, and give the problem in two sentences from facts 1 and 2. If the intent is update or validate, say the document is already in the folder."
        msg = call(first, st["owner_sid"], True, str(scratch), [])
    else:
        msg = call(st["pending"], st["owner_sid"], False, str(scratch), [])
    if not st.get("owner_msg"): st["tr_len"] = len(tr.read_text())  # where this turn starts in the transcript: a retry cuts back to here
    st["owner_msg"] = msg; put(state_f, json.dumps(st))
    if n == 1:
        prompt = (f"Read and follow skills/spec-builder/SKILL.md. Mode: {a.mode}. Intent: {intent}. Path: {path}. "
                  f"Read skills/spec-builder/references/engine.md, the mode file and the template first. A person is present and answers in chat, "
                  f"one turn at a time. The endeavour folder E is {out}. Read what is there; write every file inside {out} and nothing outside it"
                  f"{' (this is a validate run: change nothing)' if intent == 'validate' else ''}. "
                  f"Your reply is the chat message to the owner. Owner's first message:\n{msg}")
    elif resumed_now:
        prompt = "[This run was stopped and has been resumed. Follow the resume rule of engine.md first.]\n" + msg
    else:
        prompt = msg
    if st.get("reply") is None:  # a saved reply means the call finished and only the later save failed: never replay it
        st["reply"] = call(prompt, st["skill_sid"], n == 1, str(root), grant); put(state_f, json.dumps(st))
    reply = st["reply"]
    resumed_now = False
    mark, txt = f"### T{n} · owner\n", tr.read_text()
    if st.get("tr_len") is not None: txt = txt[:st["tr_len"]]  # a stop between the append and the state save: the retry replaces that turn, never doubles it
    put(tr, txt + f"{mark}{msg}\n### T{n} · skill\n{reply}\n")
    st.update(turn=n, pending=reply, owner_msg=None, reply=None, tr_len=None, done=_is_done(reply, n, initial_docs))
    put(state_f, json.dumps(st))
    if st["done"]:
        print(f"finished after {n} turns; cost USD {cost:.2f}; transcript {tr}"); break
    if a.stop_after and n >= a.stop_after:
        save_log(); print(f"stopped after turn {n}; cost USD {cost:.2f}; log saved as {out}/log-at-stop.md"); break
PY
