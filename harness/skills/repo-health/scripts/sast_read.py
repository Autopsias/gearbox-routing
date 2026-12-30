"""Scanner results that somebody read: which `sec.sast` findings still count.

A raw semgrep result is a question. After a person or a session reads one and finds
no fault, a `kind=sast` row in `.claude/health/accepted-risks.json` stores that answer
with an end date (references/accepted-risks.md). Only results without a valid row count.
"""
import ast
import hashlib
import os
import subprocess
import textwrap
from collections import Counter

import accepted

NEAR = 10       # lines on each side that count as the context outside a Python function


def _usable_semgrep_text(val):
    s = val.strip() if isinstance(val, str) else ""
    return "" if not s or s.lower() == "requires login" else s


def _finding_record(raw):
    rule_id = str(raw.get("check_id") or "")
    path = str(raw.get("path") or "")
    extra = raw.get("extra") if isinstance(raw.get("extra"), dict) else {}
    severity = str(extra.get("severity") or "WARNING").upper()
    start = raw.get("start") if isinstance(raw.get("start"), dict) else {}
    loc = f"{start.get('line', '')}:{start.get('col', '')}"
    token = _usable_semgrep_text(extra.get("lines")) or _usable_semgrep_text(extra.get("fingerprint"))
    seed = f"{rule_id}\0{path}\0{loc}\0{token}" if token else f"{rule_id}\0{path}\0{loc}"
    fp = hashlib.sha256(seed.encode("utf-8", errors="replace")).hexdigest()[:32]
    return {"rule_id": rule_id, "path": path, "severity": severity, "fingerprint": fp}


class _Source:
    """One file at one commit. `key` is None when the text cannot be read for certain."""

    def __init__(self, repo, commit, path):
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        p = subprocess.run(["git", "show", f"{commit}:{path}"], cwd=repo, env=env,
                           capture_output=True)
        text = p.stdout.decode("utf-8", "surrogateescape").replace("\r\n", "\n")
        self.path, self.functions = path, []
        # A lone carriage return is a line end for Python and not for others.
        self.lines = text.split("\n") if p.returncode == 0 and "\r" not in text else []
        if path.endswith(".py") and self.lines:
            try:
                self.functions = [
                    (min([n.lineno, *(d.lineno for d in n.decorator_list)]), n.end_lineno or n.lineno)
                    for n in ast.walk(ast.parse(p.stdout))
                    if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
            except (SyntaxError, ValueError, RecursionError, MemoryError):
                self.lines = []

    def key(self, rule_id, first, last):
        """Rule, path, matched text and the part that a reader had to read: the outermost
        function around, else NEAR lines on each side."""
        if not 1 <= first <= last <= len(self.lines):
            return None
        own = [(a, b) for a, b in self.functions if a <= first and last <= b]
        top, end = max(own, key=lambda f: f[1] - f[0]) if own else (max(1, first - NEAR), last + NEAR)
        matched = "\n".join(ln.strip() for ln in self.lines[first - 1:last])
        around = textwrap.dedent("\n".join(ln.rstrip() for ln in self.lines[top - 1:end]))
        seed = "\0".join((rule_id, self.path, matched, around)).encode("utf-8", "surrogateescape")
        return f"{self.path}#{hashlib.sha256(seed).hexdigest()[:16]}"


def identity(finding):
    """Equal findings of two scans. With the key, so changed text is never the old finding."""
    return tuple(finding.get(k, "") for k in ("rule_id", "path", "fingerprint", "key"))


def records(repo, commit, raw_results):
    """The findings to store, each with its `line`, `end` and `key` (`_Source.key`). The key
    survives a move and dies with a change. A finding without a key always counts."""
    sources, findings = {}, []
    for raw in raw_results:
        finding = _finding_record(raw)
        findings.append(finding)
        path = finding["path"]
        source = sources.get(path) or _Source(repo, commit, path)
        sources[path] = source
        try:
            first, last = int(raw["start"]["line"]), int(raw["end"]["line"])
        except (KeyError, TypeError, ValueError):
            first = last = 0        # no place, so no key: the finding counts
        finding.update(line=first, end=last)
        key = source.key(finding["rule_id"], first, last)
        if key:
            finding["key"] = key
    return findings


def refresh(repo, commit, findings):
    """A weekly scan does not report an old finding again. So look for the text of each key
    in the new commit: found, the line moves; not found, the key goes and the finding counts."""
    sources, fresh = {}, []
    for old in findings:
        finding = dict(old)
        key = finding.pop("key", None)
        if key:
            path, size = finding["path"], finding["end"] - finding["line"]
            source = sources.get(path) or _Source(repo, commit, path)
            sources[path] = source
            starts = [finding["line"], *range(1, len(source.lines) - size + 1)]
            now = next((n for n in starts
                        if source.key(finding["rule_id"], n, n + size) == key), None)
            if now:
                finding.update(line=now, end=now + size, key=key)
        fresh.append(finding)
    return fresh


def split(repo, findings, today=None):
    """(findings that count, note). One valid row covers ONE finding: a second equal
    line in the same file can get its value from another place, so it needs its own row."""
    rows, problems = accepted.load_rows(repo) if findings else ([], [])
    rows = [r for r in rows if r["kind"] == "sast"]
    valid = [r for r in rows if accepted.classify([r], [("sast", r["id"])], today)[0]]
    left = Counter(r["id"] for r in valid)
    counted, covered = [], 0
    for f in findings:
        if left[f.get("key")] > 0:
            left[f["key"]] -= 1
            covered += 1
        else:
            counted.append(f)
    notes = [f"{covered} read before, no fault, next end date "
             f"{min(r['expires'] for r in valid)}"] if covered else []
    lapsed = {f.get("key") for f in counted} & {r["id"] for r in rows if r not in valid}
    notes += [f"{len(lapsed)} rows expired or not valid"] if lapsed else []
    return counted, "; ".join(notes + problems)
