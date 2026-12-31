"""The command of Orca (https://github.com/stablyai/orca). When Orca is not there, a call to it fails as any missing program does.

On Linux a bare `orca` is mostly the screen reader of GNOME, and a call starts it: it begins to talk. There Orca's own command is
`orca-ide`, and only the terminals of Orca put its `orca` first (https://orca.dev/docs/cli/overview)."""
import os
import shutil
import sys
from pathlib import Path

MAC_APP = "/Applications/Orca.app/Contents/Resources/bin/orca"            # launchd has a short PATH


def orca_path():
    linux = sys.platform.startswith("linux")
    name = os.environ.get("ORCA_CLI_COMMAND") or ("orca-ide" if linux and not os.environ.get("ORCA_TERMINAL_HANDLE") else "orca")
    return shutil.which(name) or (name if linux else MAC_APP)


def never_here(command):
    """True when this computer has neither the command nor the data folder of Orca: then no Orca tab can be open on it."""
    if sys.platform == "darwin":
        data = [Path.home() / "Library/Application Support/orca"]
    else:
        config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
        data = [config / "orca", config / "Orca"]
    return shutil.which(command) is None and not any(d.exists() for d in data)
