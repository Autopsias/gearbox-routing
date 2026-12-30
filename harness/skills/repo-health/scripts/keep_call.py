"""The one environment of every git and gh call of the weekly job.

A repair is judged by what git and gh answer, so no setting of the user, the machine or the caller may
change an answer. The config of the repo that a call names still counts: what decides a repair is therefore
read from a new clone, which has none.
"""
import os

GH_KEPT = ("GH_TOKEN", "GH_CONFIG_DIR")     # the login; any other GH_ variable can change an answer
TEST_KEPT = ("PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "TMPDIR",
             "UV_CACHE_DIR", "XDG_CACHE_HOME")  # what a test run needs; every other variable can be a secret
DROPPED = ("KEEP_RUN_TOKEN", "VIRTUAL_ENV", "PYTHONPATH")
CONFIG = (
    ("core.attributesFile", os.devnull),    # git reads ~/.config/git/attributes also without a global config
    ("credential.helper", ""),              # forget the helpers of the repo
    ("credential.https://github.com.helper", "!gh auth git-credential"),
    ("gc.auto", "0"),                       # no work that goes on in a clone about to be deleted
    ("maintenance.auto", "false"),
)


def plain_env():
    """Without the variables that steer git, gh or pytest, and without the run token."""
    return {k: v for k, v in os.environ.items()
            if k in GH_KEPT or (k not in DROPPED and not k.startswith(("GIT_", "GH_", "PYTEST_")))}


def test_env():
    """For code under test: a pull request must not read a login from the environment."""
    return {k: os.environ[k] for k in TEST_KEPT if k in os.environ}


def env():
    """For git and gh."""
    fixed = {"GH_HOST": "github.com", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
             "GIT_ATTR_NOSYSTEM": "1", "GIT_NO_REPLACE_OBJECTS": "1", "GIT_LITERAL_PATHSPECS": "1",
             "GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_COUNT": str(len(CONFIG))}
    for n, (key, value) in enumerate(CONFIG):
        fixed |= {f"GIT_CONFIG_KEY_{n}": key, f"GIT_CONFIG_VALUE_{n}": value}
    return plain_env() | fixed
