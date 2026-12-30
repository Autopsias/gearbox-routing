"""The click check sees an agent that drives the browser or the window of Orca, and lets other work pass."""
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import orca_driver as od  # noqa: E402
import owner_word as ow  # noqa: E402

DRIVES = ["cd /x && orca browser click --page p1 e5", "orca click --element e5", "'/Applications/Orca.app/Contents/Resources/bin/orca' click --element e5",
          "subprocess.run(['orca', 'browser', 'click'])", "orca browser wait --fn 'document.forms[0].submit()'", "orca browser storage local set --key a",
          "orca browser \\\n  click --element e5", "orca --environment local click --element e5", "$ORCA browser click", '"${ORCA}" --json click --element e5',
          "orca browser --json click --element e5", "orca browser --page p1 click", '"$orca" click --element e5', "orca browser wait --fn 'a(); b.click()'",
          "orca click --text 'see --help'", "orca computer --json click --app Orca", "orca computer --json press-key --app Orca --key Return",
          "orca computer --json set-value --app Orca", "orca computer click --app Orca --element-index 26", "orca computer press-key --app pid:91593 --key Return",
          "orca computer click $A --element-index 5", "orca computer click --app com.google.Chrome --element-index 5; orca computer click --app Orca --element-index 5"]
LOOKS = ["orca browser tab list --json; orca browser wait --text Done; orca browser snapshot", "orca click --help; orca computer set-value --help",
         "orca orchestration check --terminal t; orca terminal wait --for exit; git log --grep 'orca plugin'", "orca computer get-app-state --app Orca",
         "orca computer click --app com.google.Chrome --element-index 5"]


def transcript(command, name="Bash"):
    stamp = datetime.fromtimestamp(1000, timezone.utc).isoformat()
    return json.dumps({"type": "assistant", "timestamp": stamp, "message": {"content": [{"type": "tool_use", "name": name, "input": {"command": command}}]}}).encode()


@pytest.mark.parametrize("command", DRIVES)
def test_a_command_that_drives_orca_can_be_a_press(command):
    assert ow.used_in(ow.page_uses(transcript(command)), 900, 1100) is True
    assert ow.used_in(ow.page_uses(transcript(command)), 1001, 1100) is False        # before the time that counts


@pytest.mark.parametrize("command", LOOKS)
def test_a_command_that_only_looks_or_names_another_app_is_no_press(command):
    assert ow.used_in(ow.page_uses(transcript(command)), 900, 1100) is False


def test_the_check_of_a_command_ends_soon():
    begun = time.process_time()
    for text in ("orca " + "-a," * 50000 + "x", "orca -a " * 20000, "orca computer click " * 3000):
        assert od.in_orca(text) is ("click" in text) and not od.SHORT.search(text.replace("click", "look").encode())
    assert not od.SHORT.search(b"orca" + b"\\n " * 50000)
    assert time.process_time() - begun < 2


SOURCE = "scripts/owner_word.py"
AT = "http://127.0.0.1:%d/" % 8790


@pytest.mark.parametrize("command", [
    pytest.param("python3 press.py <<'E' " + AT + "pick\n{}\nE", id="beside", marks=pytest.mark.planted(SOURCE, r'HEREDOC.sub(r"\1", text)', 'HEREDOC.sub("", text)')),
    pytest.param("cat > d <<'E'\n{}\nE\npython3 press.py " + AT + "pick", id="after", marks=pytest.mark.planted(SOURCE, r".*?^(?=[ \t]*\3[ \t]*$)", ".*")),
    pytest.param("cat > h <<'E'\nX-Board-Token: t\nE\ncurl -H @h localhost:8790/x", id="sent-after", marks=pytest.mark.planted(SOURCE, "text if SENDS.search(text) else ", "")),
    pytest.param("python3 - <<'E'\nurlopen(Request('" + AT + "pick', b'{}', {'x-board-token': t}))\nE", id="small-letters",
                 marks=pytest.mark.planted(SOURCE, "text if SENDS.search(text) else ", "")),
    pytest.param("nc 127.0.0.1 8790 <<'E'\nPOST /pick HTTP/1.1\nX-Board-Token: t\n\n{}\nE", id="other-program", marks=pytest.mark.planted(SOURCE, "|nc|ncat|", "|")),
    pytest.param("curl -d @d -H 'x-board-token: t' localhost:8790/x", id="no-heredoc", marks=pytest.mark.planted(SOURCE, '"X-Board-Token", re.I', '"X-Board-Token"')),
    pytest.param("cat > p.mjs <<'E'\nopen('" + AT + "')\nE\nnode p.mjs", id="script", marks=pytest.mark.planted(SOURCE, r"(?![.-]\w)|\b(?:node|bun|deno)\b", r"(?![.-]\w)"))])
def test_a_press_with_a_heredoc_still_counts(command):
    assert ow.used_in(ow.page_uses(transcript(command)), 900, 1100) is True


def test_an_edit_of_the_code_of_the_page_is_no_press():
    """An agent that built the page edited its routes in a heredoc, and that edit refused the owner's clicks for ten minutes."""
    edit = ("cat > e.py <<'EOF'\nsub(B, '(\"/pick\", \"/coordinator\")', '(\"/pick\", \"/coordinator\", \"/followup\")')\nBOARD = '" + AT + "'\n"
            "headers: { \"X-Board-Token\": token }\nEOF\npython3 e.py && git diff --stat")
    assert ow.used_in(ow.page_uses(transcript(edit)), 900, 1100) is False
    assert ow.used_in(ow.page_uses(transcript(edit.replace("cat > e.py", "python3 -"))), 900, 1100) is False
