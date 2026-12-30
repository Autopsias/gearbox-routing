"""The premise block the human-gate digest opens with (trust-run Step 6c).

Each premise is {"claim", "label", "source"}; label is requirement, plan
milestone or author assumption. The owner ticks each one before reading the
findings, because a source makes a premise traceable, not true."""
import html as _html


def esc(s) -> str:
    return _html.escape(str(s if s is not None else ""))


def premises_md(d: dict) -> list:
    if not d.get("premises"):
        return []
    rows = ["- [ ] %s — **%s** (%s)" % (p.get("claim", ""), p.get("label", "unlabelled"),
                                        p.get("source", "no source")) for p in d["premises"]]
    return ["## Premises — tick each one you accept as a requirement", ""] + rows + [""]


def premises_html(d: dict) -> str:
    if not d.get("premises"):
        return ""
    items = "".join(
        '<li><label><input type="checkbox"> %s <strong>%s</strong> <span class="muted">(%s)'
        '</span></label></li>' % (esc(p.get("claim", "")), esc(p.get("label", "unlabelled")),
                                  esc(p.get("source", "no source"))) for p in d["premises"])
    return ('<section class="premises"><h2>Premises: tick each one you accept as a '
            'requirement</h2><ul>%s</ul></section>' % items)
