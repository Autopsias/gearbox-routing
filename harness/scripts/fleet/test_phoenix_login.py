"""The API key a Phoenix host asks for: sent, never invented, and its absence said out loud."""

import json
from datetime import datetime, timezone

import collect_api_spend as api
import phoenix_api as gql
import pytest


class Answer:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return json.dumps({"data": {}}).encode()


@pytest.fixture
def sent(monkeypatch):
    requests = []
    monkeypatch.setattr(gql, "KEY_FILES", {})
    monkeypatch.setattr(api, "KEY_FILES", gql.KEY_FILES)
    monkeypatch.setattr(gql.urllib.request, "urlopen",
                        lambda request, **_: requests.append(request) or Answer())
    return requests


def test_the_key_goes_only_to_the_host_that_has_one(sent, tmp_path):
    key = tmp_path / "k"
    key.write_text("abc123\n")
    gql.KEY_FILES["http://one"] = str(key)
    gql.post("http://one", "{ a }")
    gql.post("http://two", "{ a }")
    assert sent[0].get_header("Authorization") == "Bearer abc123"
    assert sent[1].get_header("Authorization") is None


def test_a_redirect_does_not_carry_the_key(sent, tmp_path):
    key = tmp_path / "k"
    key.write_text("abc123")
    gql.KEY_FILES["http://one"] = str(key)
    gql.post("http://one", "{ a }")
    assert "Authorization" not in sent[0].headers  # urllib copies only these on a redirect
    assert sent[0].unredirected_hdrs["Authorization"] == "Bearer abc123"


@pytest.mark.parametrize("content", [None, "  \n", "abc123\nsecond-line"])
def test_an_unusable_key_names_the_file_and_sends_nothing(sent, tmp_path, content):
    key = tmp_path / "k"
    if content is not None:
        key.write_text(content)
    repo = {"name": "example-project", "phoenix": {"url": "http://one", "key_file": str(key)}}
    _, host = api.probe_one(repo, {}, {"network": True}, datetime.now(timezone.utc))
    assert host["status"] == "unreachable"
    assert str(key) in host["error"]
    assert "abc123" not in host["error"]
    assert sent == []
