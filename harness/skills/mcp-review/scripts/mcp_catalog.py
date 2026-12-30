"""Summarize sanitized tools/list captures locally. Missing metadata is a review lead."""

import argparse
import json
from pathlib import Path


def page_tools(page, last):
    if not isinstance(page, dict) or "error" in page:
        raise ValueError("expected a successful tools/list response")
    result = page.get("result", page)
    if not isinstance(result, dict) or result.get("resultType", "complete") != "complete":
        raise ValueError("expected a completed result")
    if not isinstance(result.get("tools"), list):
        raise ValueError("expected a tools array")
    if "nextCursor" in result and not isinstance(result["nextCursor"], str):
        raise ValueError("invalid cursor")
    if last == ("nextCursor" in result):
        raise ValueError("incomplete or misordered capture, check nextCursor on every page")
    return result["tools"]


def tool_name(entry):
    if not isinstance(entry, dict) or not isinstance(entry.get("name"), str) or not entry["name"].strip():
        raise ValueError("expected a named tool")
    if not isinstance(entry.get("inputSchema"), dict):
        raise ValueError("expected inputSchema")
    if not isinstance(entry.get("annotations", {}), dict):
        raise ValueError("expected an annotations object")
    return entry["name"]


def load_catalog(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError) as exc:
        raise ValueError("cannot read catalog as UTF-8 JSON") from exc
    pages = data if isinstance(data, list) else [data]
    if not pages:
        raise ValueError("no response pages")
    tools = {}
    for index, page in enumerate(pages):
        for entry in page_tools(page, index == len(pages) - 1):
            name = tool_name(entry)
            if name in tools:
                raise ValueError("repeated tool name, check capture scope and pagination")
            tools[name] = entry
    return tools


def encoded_fields(entry):
    # Python equates True with 1, even inside a schema or annotation.
    return {key: json.dumps(value, sort_keys=True) for key, value in entry.items()}


def compare(before, after):
    changed = {}
    for name in sorted(before.keys() & after.keys()):
        old, new = encoded_fields(before[name]), encoded_fields(after[name])
        keys = old.keys() | new.keys()
        fields = sorted(k for k in keys if old.get(k) != new.get(k))
        if fields:
            changed[name] = fields
    return {"added": sorted(after.keys() - before.keys()),
            "removed": sorted(before.keys() - after.keys()), "changed": changed}


def summarize(tools):
    missing = {key: [] for key in ("title", "description", "outputSchema", "readOnlyHint")}
    for name in sorted(tools):
        entry = tools[name]
        hints = entry.get("annotations", {})
        if not (entry.get("title") or hints.get("title")):
            missing["title"].append(name)
        if not entry.get("description"):
            missing["description"].append(name)
        if not isinstance(entry.get("outputSchema"), dict):
            missing["outputSchema"].append(name)
        if not isinstance(hints.get("readOnlyHint"), bool):
            missing["readOnlyHint"].append(name)
    return {"count": len(tools), "names": sorted(tools), "missing": missing}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path, nargs="?")
    args = parser.parse_args(argv)
    try:
        catalogs = [load_catalog(path) for path in (args.baseline, args.candidate) if path]
    except ValueError as exc:
        parser.error(str(exc))
    report: dict = {"catalogs": [summarize(catalog) for catalog in catalogs]}
    if args.candidate:
        report["diff"] = compare(*catalogs)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
