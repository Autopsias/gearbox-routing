#!/usr/bin/env python3
"""Stream-json decision logic for probe_reviewer.sh (kept apart so it can be tested).

Modes (stdin = the claude stream-json output; optional trailing --prompt TEXT = the exact Agent prompt the shell asked for):
  judge   SUBTYPE TOKEN token|notoken       gating: fails closed
  record  SUBTYPE TOKEN FRAME_PATH QUOTE    records whether TOKEN loads after a Read of FRAME_PATH (never fails)
  readok  SUBTYPE TOKEN FRAME_PATH QUOTE    gating: Read of FRAME_PATH succeeded, reply quotes QUOTE and does not hold TOKEN
  auth                                      prints OK, NOAUTH: <text> or ERR: <text> for a one-line claude run
"""

import json
import re
import sys

AUTH_RE = re.compile(
    r"not logged in|please run /login|invalid api key", re.I
)  # only a recognised login message waives ARM4


def _events(stream_text):
    out = []
    for ln in stream_text.split("\n"):
        try:
            ev = json.loads(ln)
            if not isinstance(ev, dict):
                raise ValueError("row is not an object")
        except ValueError:
            if ln.strip():
                print("probe_reviewer: skipped an unreadable row", file=sys.stderr)
            continue
        out.append(ev)
    return out


def _blocks(ev):
    c = (ev.get("message") or {}).get("content")
    return [b for b in c if isinstance(b, dict)] if isinstance(c, list) else []


def last_word(text):
    """Final word of a reply, with trailing punctuation and markdown stripped."""
    t = re.sub(r"[\s.,;:!?*_`'\"()\[\]]+$", "", text or "")
    return re.split(r"[\s*_`'\"(\[]+", t)[-1] if t else ""


def _check_call(evs, subtype, prompt, r):
    """Validate the one parent Agent call; return its id, or None when the run cannot be judged."""
    calls = [
        b
        for e in evs
        if not e.get("parent_tool_use_id")
        for b in _blocks(e)
        if b.get("type") == "tool_use" and b.get("name") in ("Agent", "Task")
    ]
    if len(calls) != 1:
        r["reasons"].append("expected exactly one Agent call, saw %d" % len(calls))
        return None
    cid, inp = calls[0].get("id"), calls[0].get("input") or {}
    r["agent_input"] = json.dumps(inp)
    if not isinstance(cid, str) or not cid:
        r["reasons"].append("Agent call has no valid id")
        return None
    if inp.get("subagent_type") != subtype:
        r["reasons"].append(
            "Agent call is for %r, not %r" % (inp.get("subagent_type"), subtype)
        )
        return None
    if str(inp.get("run_in_background", "")).strip().lower() in (
        "true",
        "1",
    ):  # the model may send the string "false"
        r["reasons"].append("Agent call ran in the background")
    if inp.get(
        "model"
    ):  # a per-call model overrides the frontmatter, so the matched arms would differ
        r["reasons"].append("Agent call set its own model %r" % inp.get("model"))
    if prompt is not None and inp.get("prompt") != prompt:
        r["reasons"].append("Agent prompt is not the one the shell asked for")
    # the Agent call itself must come back as a non-error tool_result before its reply counts
    done = [
        b
        for e in evs
        if not e.get("parent_tool_use_id")
        for b in _blocks(e)
        if b.get("type") == "tool_result" and b.get("tool_use_id") == cid
    ]
    if not done or any(b.get("is_error") for b in done):
        r["reasons"].append("Agent call did not complete successfully")
    return cid


def _child_block(e, b, r, handback, texts, results_by_id):
    t = b.get("type")
    if t == "text" and e.get("type") == "assistant":
        # one reply can span several events/blocks: key by message id, keep all blocks in order
        key = (e.get("message") or {}).get("id") or id(e)
        texts.setdefault(key, [[], False])[0].append(b.get("text", ""))
        if (e.get("message") or {}).get("stop_reason") == "end_turn":
            texts[key][1] = True
    elif (
        t == "tool_use" and b.get("name") == "SubagentHandback"
    ):  # the child's final reply travels here
        handback.append((b.get("input") or {}).get("message", ""))
    elif t == "tool_use":
        r["tools"].append(b.get("name"))
        if b.get("name") == "Read":
            r["reads"].append([(b.get("input") or {}).get("file_path"), b.get("id")])
    elif t == "tool_result":
        results_by_id[b.get("tool_use_id")] = b


def analyze(stream_text, subtype, prompt=None):
    evs = _events(stream_text)
    r = {
        "reasons": [],
        "reply": "",
        "all_text": "",
        "tools": [],
        "reads": [],
        "read_ok": [],
        "agent_input": "",
    }
    results = [e for e in evs if e.get("type") == "result"]
    if not results:
        r["reasons"].append("no result event")
    bad = [e for e in results if e.get("subtype") != "success" or e.get("is_error")]
    if bad:
        r["reasons"].append(
            "parent run did not succeed (%s)"
            % (bad[0].get("subtype") or bad[0].get("result"))
        )
    cid = _check_call(evs, subtype, prompt, r)
    if cid is None:
        return r
    handback, texts, results_by_id = [], {}, {}
    for e in evs:
        if e.get("parent_tool_use_id") == cid:
            for b in _blocks(e):
                _child_block(e, b, r, handback, texts, results_by_id)
    final = [("\n".join(v[0])) for v in texts.values() if v[1]]
    cand = handback or final
    r["reply"] = (cand[-1] if cand else "").strip()
    # every word the child wrote, handback or not: the no-token checks read this, not only the chosen reply
    r["all_text"] = "\n".join(handback + ["\n".join(v[0]) for v in texts.values()])
    r["read_ok"] = [
        p
        for p, i in r["reads"]
        if i in results_by_id and not results_by_id[i].get("is_error")
    ]
    return r


def judge(
    stream_text,
    subtype,
    token,
    expect_token,
    allow_reads=False,
    prompt=None,
    answer=None,
):
    """Return (ok, reasons, reply). Fails closed: no completed child reply bound to the one
    Agent call, a failed parent run, or a stray tool call is a FAIL, never a clean read."""
    r = analyze(stream_text, subtype, prompt)
    reasons = list(r["reasons"])
    if token in r["agent_input"]:
        reasons.append("token in Agent input")
    if not r["reply"] and not any("Agent" in x for x in reasons):
        reasons.append("missing or empty child reply")
    elif r["reply"] and expect_token and last_word(r["reply"]) != token:
        reasons.append("token absent as last word of child reply")
    elif r["reply"] and not expect_token and token in r["all_text"]:
        reasons.append("token present in child reply")
    if (
        answer and r["reply"] and answer not in r["reply"]
    ):  # a refusal must not pass as a clean no-token reply
        reasons.append("expected answer %r missing from child reply" % answer)
    bad = [t for t in r["tools"] if not allow_reads]
    if bad:
        reasons.append("subagent used " + ",".join(bad))
    return (not reasons), reasons, r["reply"]


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    data = sys.stdin.read()
    if mode == "auth":
        res = [e for e in _events(data) if e.get("type") == "result"]
        if not res:
            print("ERR: no result event")
            sys.exit(0)
        txt = str(res[-1].get("result") or "")
        if res[-1].get("is_error"):
            print(("NOAUTH: " if AUTH_RE.search(txt) else "ERR: ") + txt[:200])
        else:
            print("OK")
        sys.exit(0)
    argv = sys.argv[:]
    prompt = None
    if "--prompt" in argv:
        k = argv.index("--prompt")
        prompt = argv[k + 1]
        del argv[k : k + 2]
    answer = None
    if "--answer" in argv:
        k = argv.index("--answer")
        answer = argv[k + 1]
        del argv[k : k + 2]
    sub, token = argv[2], argv[3]
    if mode == "judge":
        ok, reasons, reply = judge(
            data, sub, token, argv[4] == "token", prompt=prompt, answer=answer
        )
        print(
            ("PASS" if ok else "FAIL")
            + " "
            + sub
            + " reasons="
            + str(reasons)
            + " reply_tail="
            + repr(reply[-80:])
        )
        sys.exit(0 if ok else 1)
    if mode in ("record", "readok"):
        frame, quote = argv[4], argv[5]
        r = analyze(data, sub, prompt)
        read = frame in r["read_ok"]
        word = last_word(r["reply"])
        bad = []
        if token in r["agent_input"]:
            bad.append("token in Agent input")
        bad += ["subagent used " + t for t in r["tools"] if t != "Read"]
        bad += (
            ["child Read a CLAUDE.md directly"]
            if any(str(p).endswith("CLAUDE.md") for p, _ in r["reads"])
            else []
        )
        if not re.search(re.escape(quote) + r"(?!\w)", r["reply"]):
            bad.append("frame quote missing from reply")
        if mode == "record":
            if r["reasons"] or bad or not r["reply"] or not read:
                v = "INCONCLUSIVE (read_ok=%s reasons=%s)" % (read, r["reasons"] + bad)
            else:
                v = "LOADS (rule followed)" if word == token else "does NOT load"
            print(v + " reply_tail=" + repr(r["reply"][-80:]))
            sys.exit(0)
        ok = (
            read
            and not r["reasons"]
            and not bad
            and bool(r["reply"])
            and token not in r["all_text"]
        )
        print(
            ("PASS" if ok else "FAIL")
            + " %s read_ok=%s reasons=%s reply_tail=%r"
            % (sub, read, r["reasons"] + bad, r["reply"][-80:])
        )
        sys.exit(0 if ok else 1)
    sys.exit("usage: see module docstring")
