"""Which GitHub repository gets the snapshots (contract section 5).

Usually `origin`. A repository whose merges stay on this machine names its private test copy in `git config cirun.remote`.
Another name than origin, with a DISABLED:// push URL, keeps every other tool away from it: a plan does not merge there,
and no new branch starts from its old default branch. Only cirun pushes to it, by its fetch URL.
"""
import os

import cirun_lib as L
from cirun_lib import Fail

DISABLED = "DISABLED://"


def _urls(top, key):
    return [u for u in L.run(["git", "config", "--get-all", key], cwd=top).stdout.splitlines() if u.strip()]


def _closed(top, name):
    """True for a cirun.remote that is closed for all other pushes. A closed origin stays closed for cirun too."""
    return name != "origin" and [u[:len(DISABLED)] for u in _urls(top, f"remote.{name}.pushurl")] == [DISABLED]


def push_to(top):
    name = L.remote(top)
    return _urls(top, f"remote.{name}.url")[0] if _closed(top, name) else name


def destination(top):
    """The one GitHub slug that the remote's fetch URL and push URL both resolve to, else exit 2 ambiguous_remote.

    Reads the raw config (url / pushurl) so a second push URL is visible (P18) and a local
    url.<base>.insteadOf rewrite cannot hide the slug.
    """
    name = L.remote(top)
    fetch = _urls(top, f"remote.{name}.url")
    push = (not _closed(top, name) and _urls(top, f"remote.{name}.pushurl")) or fetch
    if len(fetch) != 1 or len(push) != 1:
        raise Fail(2, "ambiguous_remote", f"{name} needs exactly one fetch URL and one push URL (got {len(fetch)}/{len(push)})")
    if _closed(top, name) and L.no_password(fetch[0]) != fetch[0].replace("//git@", "//***@"):
        raise Fail(2, "ambiguous_remote", f"the URL of {name} holds a login: cirun pushes by that URL, and the process list would show it")
    sf, sp = L.parse_slug(fetch[0]), L.parse_slug(push[0])
    if not sf or not sp or sf.lower() != sp.lower():
        raise Fail(2, "ambiguous_remote", f"{name} fetch URL {fetch[0]!r} and push URL {push[0]!r} are not one github.com slug")
    return sf


def still_leads_to(rec):
    """True when the folder of this attempt still sends to the repository that got its snapshot. After a change of the setting, the
    empty answer of another repository would look like a finished cleanup while the code stays in the old one."""
    try:
        return os.path.isdir(rec["toplevel"]) and destination(rec["toplevel"]).lower() == rec["repo"].lower()
    except Fail:
        return False


def is_public(st, visibility):
    """A test copy under its own name must be private: its owner allowed the code only there."""
    if visibility != "private" and L.remote(st.top) != "origin":
        raise Fail(75, "not_private", f"{st.slug} is {visibility or 'of unknown visibility'}, and cirun.remote needs a private repository: nothing was sent")
    return visibility == "public"
