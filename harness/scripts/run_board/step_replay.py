"""Which of the owner's past task steps would the coordinator give back? The measurement of the return rule, also.

    python3 scripts/run_board/step_replay.py          three real runs of the live rules; each costs about $0.05

The truth is what the owner answered for each step in picks.ndjson. A past step has the text of its question, not its reasons.
"""
import re
import time
from concurrent.futures import ThreadPoolExecutor

import coordinator as co
import returns

ANSWERED = re.compile(r"\s*\d+\. (Do it for me|Skip|I did it): (.*)")


def cards(picks):
    """The answered cards with steps, in the form that the live run reads. `said` holds the owner's answer for each step."""
    out = []
    for p in co.ow.picks(picks):
        if p.get("key") != "steps":
            continue
        found = [m for line in str(p.get("option")).split("\n") if (m := ANSWERED.match(line))]
        out.append({"id": p["card"], "tab": p.get("tab") or p.get("source"), "why": [p.get("question") or ""],
                    "steps": [{"text": m[2]} for m in found], "said": [m[1] for m in found]})
    return out


def main():
    past = cards(co.ow.PICKS)
    flat = [(c, i, said) for c in past for i, said in enumerate(c["said"], 1)]
    for_me = sum(said == "Do it for me" for _, _, said in flat)
    rules = co.RULES % {"mark": "replay", "orders": co.MAX_ORDERS, "message": co.MAX_MESSAGE // 2, "note": co.MAX_NOTE, "mode": ""} + "\n" + returns.RULE
    prompt = "It is %s now.\n\nTASKS FOR THE OWNER\n[[DATA replay\n%s\nEND replay]]" % (time.strftime("%d %b %H:%M"), "\n".join(returns.rows(past)))
    print("%d cards, %d steps, %d answered with 'Do it for me', %d characters of input\nRULE:\n%s" % (len(past), len(flat), for_me, len(prompt), returns.RULE))
    with ThreadPoolExecutor(3) as pool:
        runs = list(pool.map(lambda _: co.claude(rules, prompt), range(3)))
    counts = []
    for n, (answer, cost, error) in enumerate(runs, 1):
        if not answer:
            print("run %d ERROR %s" % (n, error))
            continue
        named = {(r.get("card"), r.get("step")) for r in answer.get("returns") or []}
        back = [(c, i, said) for c, i, said in flat if (c["id"], i) in named]
        counts.append(sum(said == "Do it for me" for _, _, said in back))
        print("\nrun %d, $%.3f: returns %d of %d 'Do it for me' and %d of the other %d" % (n, cost, counts[-1], for_me, len(back) - counts[-1], len(flat) - for_me))
        for c, i, said in back:
            print("  returned [%s] %s" % (said, returns.short(c["steps"][i - 1]["text"], 150)))
        for c, i, said in flat:
            if (c["id"], i) not in named:
                print("  kept     [%s] %s" % (said, returns.short(c["steps"][i - 1]["text"], 150)))
    if len(counts) == 3:
        print("\nmiddle run: %d of %d" % (sorted(counts)[1], for_me))


if __name__ == "__main__":
    main()
