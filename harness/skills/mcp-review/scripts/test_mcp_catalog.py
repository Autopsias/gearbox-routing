"""Public CLI checks with synthetic tool pages, no client or network required."""

import json

import pytest

from mcp_catalog import main


def tool(name):
    return {"name": name, "inputSchema": {"type": "object"}}


def capture(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")
    return str(path)


def test_reports_review_candidates_without_printing_tool_contents(tmp_path, capsys):
    read = dict(tool("lookup"), description="private sample", annotations={"readOnlyHint": False})
    page = {"jsonrpc": "2.0", "id": 1, "result": {"tools": [read, tool("save")]}}
    main([capture(tmp_path / "list.json", page)])
    out = capsys.readouterr().out
    assert "private sample" not in out
    report = json.loads(out)["catalogs"][0]
    assert report["names"] == ["lookup", "save"]
    assert report["missing"]["description"] == ["save"]
    assert report["missing"]["readOnlyHint"] == ["save"]
    assert report["missing"]["outputSchema"] == ["lookup", "save"]


def test_detects_schema_only_change_across_pages(tmp_path, capsys):
    before = [{"tools": [tool("keep"), tool("edit")], "nextCursor": "sensitive"},
              {"tools": [tool("old")]}]
    updated = dict(tool("edit"), inputSchema={"type": "object", "required": ["key"]})
    after = {"resultType": "complete", "tools": [tool("new"), updated, tool("keep")]}
    main([capture(tmp_path / "before", before), capture(tmp_path / "after", after)])
    out = capsys.readouterr().out
    assert "sensitive" not in out
    assert json.loads(out)["diff"] == {
        "added": ["new"], "removed": ["old"], "changed": {"edit": ["inputSchema"]},
    }


@pytest.mark.parametrize("bad", [
    {"tools": [], "nextCursor": "private-token"},
    [{"tools": []}, {"tools": []}],
    {"tools": [tool("repeat"), tool("repeat")]},
    {"tools": [{"name": "missing-schema"}]},
    {"error": {"message": "private-token"}},
    {"resultType": "input_required", "tools": []},
    {"tools": "private-token"},
    {"tools": [dict(tool("read"), annotations="bad")]},
    [],
])
def test_bad_candidate_never_looks_like_tool_removal(tmp_path, capsys, bad):
    baseline = capture(tmp_path / "before", {"tools": [tool("keep")]})
    with pytest.raises(SystemExit) as failure:
        main([baseline, capture(tmp_path / "bad", bad)])
    assert failure.value.code == 2
    streams = capsys.readouterr()
    assert not streams.out
    assert "private-token" not in streams.err


@pytest.mark.parametrize("data", [b"private-token", b"\xff"])
def test_unreadable_input_stops_without_printing_contents(tmp_path, capsys, data):
    path = tmp_path / "list.json"
    path.write_bytes(data)
    with pytest.raises(SystemExit) as failure:
        main([str(path)])
    assert failure.value.code == 2
    streams = capsys.readouterr()
    assert not streams.out
    assert "cannot read catalog" in streams.err
    assert "private-token" not in streams.err


def test_invalid_hint_cannot_hide_behind_boolean_equality(tmp_path, capsys):
    annotated = dict(tool("open"), annotations={"readOnlyHint": True, "title": "Open"})
    changed = dict(annotated, annotations={"readOnlyHint": 1, "title": "Open"})
    main([capture(tmp_path / "old", {"tools": [annotated]}),
          capture(tmp_path / "new", {"tools": [changed]})])
    report = json.loads(capsys.readouterr().out)
    assert report["catalogs"][1]["missing"]["title"] == []
    assert report["catalogs"][1]["missing"]["readOnlyHint"] == ["open"]
    assert report["diff"]["changed"] == {"open": ["annotations"]}
