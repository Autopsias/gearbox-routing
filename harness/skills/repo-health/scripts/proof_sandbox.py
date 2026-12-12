"""The sandbox half of proof_run.py: the read/write profile, the canary and the process runner.

Why it exists: the proof pass runs test code that an agent wrote, against a copy of a
repo, on the owner's Mac. The tests may read only the copy, their own folder and the
dependency folders the owner named; they may write only `out/`; they cannot open a
network connection. Linux is not covered: without `sandbox-exec` the verdict is
`not_run`, never a run without the sandbox.

Known limits (state them in any report built on this):
  - A secret stored under a name outside the deny list (`.env*`, `.netrc`, `.npmrc`,
    `.pypirc`, `id_rsa*`, `id_ed25519*`) in a folder the test may read stays readable.
    `*.pem` is not on the list because certifi needs one.
  - Source that somebody put inside a venv or node_modules folder stays readable,
    because those folders are allowed by their kind (`pyvenv.cfg` or the name).
  - The folders above the run folder (HOME, ...) cannot be listed. A pytest command must say
    `--confcutdir {run}`, or pytest looks for conftest.py in HOME and fails on a denied name.
  - A fixed folder (/usr, /usr/local, ...) is readable as a whole; a target that
    lies under one gives `not_run`.
  - A test can read the exec-time environment of any process of the same user through sysctl
    KERN_PROCARGS2. Probed: no `process-info*` or `sysctl-read` deny stops it.
    Owner decision: accepted limit, reduced. The CLI restarts itself once with an
    allow-list environment (`proof_run.clean_env`), so the tool's own process holds none of the
    caller's variables. Programs above the tool (the shell, the Claude session) stay readable.
  - The test may read the repo's own committed files in the copy, but not `copy/.git`
    (a committed `.env` lives there as an object). A test that needs git itself will fail.
  - Network: `network-outbound` and `network-inbound` are both denied, so a test can neither
    connect out nor bind and listen (probed: a listening socket answered on the Mac's
    network address). A tool that binds a socket at start-up fails; pytest-rerunfailures does,
    so a command that uses the large service repo's venv must say `-p no:rerunfailures`. The flag belongs in
    the test command, never in this tool.
  - Services outside the sandbox: the profile starts from `(allow default)`, so every macOS service
    was open unless somebody closed it. Since 2026-12-03 ALL `mach-lookup` is denied and only
    `MACH_ALLOWED` is let back in (each entry has its reason). Probed with the large service repo's venv and node 22:
    pytest (asyncio, subprocess, time zone, ssl) and node ran; the one loss was `pwd.getpwuid`, which
    the libinfo entry restores. This closes LaunchServices lookups, the keychain, the preferences
    service (cfprefsd) and any service nobody listed. `(deny user-preference-read)` and
    `(deny user-preference-write)` are set as well (probed with a planted test domain and an unsandboxed
    control: both refused), and `(deny lsopen)` and `(deny appleevent-send)` stay. Not covered: a
    service reachable without a Mach lookup (none known), and the clipboard (not probed: a probe would
    touch the owner's own clipboard).
  - out/ is the one writable folder. The profile denies write on the `out` entry itself, so a test
    cannot remove, rename or replace it with a link; files inside stay writable. The unsandboxed parent
    also never follows a link there: `unlink_in_dir` and `proof_verdict.parse_report` open out/ with
    O_NOFOLLOW and work from that descriptor.
  - No content of the target decides what a test may read. The inputs that can add a folder, all closed
    in `check_read_dir`, `interpreter_prefix` and `check_prefix`: `read:` (dependency folders only, inside
    and outside the target), argv0 of the test command (the real installation of an existing python or
    node; no link or file of copy/ or of the target's tracked files on the way; no pyvenv.cfg is read) and
    this tool's own sys.base_prefix (same check). PYTHONPATH, {repo} and a link inside a read folder open
    nothing: the kernel checks the real path. Limit: a whole installation is readable, so a python or node
    installed straight into a folder that also holds private files opens them. A venv with a copied
    executable (`--copies`) outside the fixed folders gives `not_run`.
  - A whole `read:` folder is readable, so a venv made in the root of another project opens that project.
  - What a test leaves in out/ may be any kind of object. The parent opens it with O_NONBLOCK and
    O_NOFOLLOW, takes regular files only, reads a bounded size and turns each error into a named refusal.
  - Nothing the parent reads or writes in the run folder (run.json, claims.json, results.json, logs, the
    canary decoys) is opened through a link: `folder_fd`, `read_file`, `write_file` and `create_new` open
    the last folder and the file with O_NOFOLLOW. Whether a folder lies in another is decided by file
    identity (`inside`), never by path text: another letter case or a firmlink names the same folder.
"""
import json
import os
import re
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path

FIXED_READ = ("/usr", "/bin", "/sbin", "/System", "/Library", "/private/etc",
              "/private/var/db", "/dev", "/usr/local")
SECRET_REGEX = (r"/\.env[^/]*$", r"/\.netrc$", r"/\.npmrc$", r"/\.pypirc$",
                r"/id_rsa[^/]*$", r"/id_ed25519[^/]*$")
# Mach services a run is allowed to look up. Everything else is denied, so a service nobody thought of
# stays closed. Each entry needs a reason; add one only when a run proves it needs it.
MACH_ALLOWED = (
    # pwd.getpwuid, getpass and git look up the user record through libinfo; without it they fail
    ("com.apple.system.opendirectoryd.libinfo", "user and group lookups (getpwuid)"),
)
SANDBOX_EXEC = "/usr/bin/sandbox-exec"      # absolute: a PATH entry such as `.` would find one in copy/
HOME_REFUSED = (".ssh", ".aws", ".claude", ".config", "Library")


class SandboxError(ValueError):
    """A named refusal: bad read folder, a path the profile cannot hold, and so on."""


# Git can start a program named in config: the fsmonitor hook (any index read), a hook, a clean filter
# (`git status`), a credential helper or ssh command (a fetch). Command-line config beats the target's own
# .git/config, the user and system config are not read at all, and no network protocol is allowed, so
# none of these can start. Probed on git 2.56: a target with core.fsmonitor set ran it on
# ls-files and check-ignore; with core.fsmonitor=false it did not. Status still ran a clean filter, so
# prepare never runs status on the target.
GIT_SAFE = ("-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", "-c", "credential.helper=",
            "-c", "protocol.allow=never", "-c", "protocol.file.allow=always")


def git_env():
    """The caller's environment without any GIT_* variable (GIT_DIR and friends override `-C`)."""
    return {**{k: v for k, v in os.environ.items() if not k.startswith("GIT_")}, "GIT_OPTIONAL_LOCKS": "0",
            "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "GIT_NO_LAZY_FETCH": "1"}


def git_argv(repo, *args):
    return ["git", *GIT_SAFE, "-C", str(repo), *args]


def _git(repo, *args):
    p = subprocess.run(git_argv(repo, *args), capture_output=True, text=True, env=git_env())
    return p.returncode, p.stdout


def inside(p, root):
    """`p` is `root` or lies in it, by file identity too: another letter case or a firmlink is the same folder."""
    return p.is_relative_to(root) or (root.exists() and any(
        os.path.samefile(q, root) for q in [p, *p.parents] if q.exists()))


def check_read_dir(raw, repo):
    """The resolved dependency folder `raw`, or SandboxError.

    Every folder must be a known dependency folder (`pyvenv.cfg`, or the name `node_modules`), because the
    `read:` line can come from the target. Refused: HOME, an ancestor of HOME or of the repo, the repo root,
    `.git`, and the credential folders under HOME. Inside the target it must also hold no tracked file and
    be git-ignored."""
    d, repo, home = Path(raw).resolve(), Path(repo).resolve(), Path.home().resolve()
    if not d.is_dir():
        raise SandboxError(f"read folder is not a folder: {raw}")
    if inside(home, d) or inside(repo, d):
        raise SandboxError(f"read folder {d} is HOME, the repo, or an ancestor of one")
    if any(inside(d, home / n) for n in HOME_REFUSED):
        raise SandboxError(f"read folder {d} holds credentials or settings")
    if inside(d, repo):
        if any(x.casefold() == ".git" for x in d.parts):      # .GIT is .git on a case-insensitive disk
            raise SandboxError(f"read folder {d} is inside .git")
        rc, out = _git(repo, "ls-files", "--", str(d))
        if rc != 0 or out.strip():
            raise SandboxError(f"read folder {d} holds tracked files of the target")
        if _git(repo, "check-ignore", "-q", str(d))[0] != 0:
            raise SandboxError(f"read folder {d} inside the target is not git-ignored")
    if not ((d / "pyvenv.cfg").is_file() or d.name == "node_modules"):
        raise SandboxError(f"read folder {d} is not a venv or node_modules")
    return d


INTERPRETER = re.compile(r"^(python[0-9.]*|node)$")


def check_prefix(p, repo):
    """The prefix `p` as a Path, or SandboxError: never the target, HOME or a credential folder, and outside
    the fixed folders only the root of a real python or node installation."""
    p, repo, home = Path(p).resolve(), Path(repo).resolve(), Path.home().resolve()
    if inside(p, repo) or inside(repo, p) or inside(home, p) or p == Path("/"):
        raise SandboxError(f"interpreter prefix {p} is, holds or lies in the target, HOME or /")
    if any(inside(p, home / n) for n in HOME_REFUSED):
        raise SandboxError(f"interpreter prefix {p} holds credentials or settings")
    if not (any(p.is_relative_to(f) for f in FIXED_READ) or any(p.glob("lib/python3*/os.py"))
            or (p / "include" / "node" / "node_version.h").is_file()):
        raise SandboxError(f"interpreter prefix {p} is not a python or node installation (a shim, or a venv with a "
                           "copied executable): name the real interpreter, or a venv that links to it")
    return p


def walk_links(path):
    """(real path, links): `path` resolved one part at a time, with every link met on the way."""
    todo, cur, links = list(reversed(Path(path).parts[1:])), Path("/"), []
    while todo:
        part = todo.pop()
        if part == "..":
            cur = cur.parent
        elif (cur / part).is_symlink():
            links.append(cur / part)
            if len(links) > 40:
                raise SandboxError(f"too many links in {path}")
            to = Path(os.readlink(cur / part))
            if to.is_absolute():
                cur, to = Path("/"), to.relative_to("/")
            todo += reversed(to.parts)
        else:
            cur = cur / part
    return cur, links


def interpreter_prefix(argv0, run_dir, repo):
    """The installation folder of the interpreter that `argv0` really is, or None (no extra folder opens).

    A relative argv0 is resolved against copy/. Nothing that the target or a test controls may decide the
    answer: no pyvenv.cfg is read, and no step from argv0 to the real file may lie in the run folder, or in
    the target unless git ignores it (a venv). The real file must be an executable named python or node."""
    run, repo = Path(run_dir).resolve(), Path(repo).resolve()
    exe = argv0 if os.sep in argv0 else shutil.which(argv0)
    if not exe:
        return None
    real, links = walk_links(os.path.join(run / "copy", exe))
    for step in [*links, real]:
        if inside(step.parent, run):
            return None
        if inside(step.parent, repo) and _git(repo, "check-ignore", "-q", str(step))[0] != 0:
            return None
    if not (INTERPRETER.match(real.name) and real.is_file() and os.access(real, os.X_OK)):
        return None
    return real.parent.parent


def _q(p):
    s = str(p)
    if '"' in s or "\n" in s or "\x00" in s:
        raise SandboxError(f"path cannot be written into a profile: {s!r}")
    return '"' + s.replace("\\", "\\\\") + '"'


def build_profile(run_dir, read_dirs, prefixes):
    """The SBPL text. Later rules win, so the secret-name deny comes last."""
    home = Path.home().resolve()
    run = Path(run_dir).resolve()
    allow = [f"(subpath {_q(p)})" for p in FIXED_READ]
    allow += [f"(subpath {_q(run)})"] + [f"(subpath {_q(Path(d).resolve())})" for d in read_dirs]
    for p in prefixes:
        p = Path(p).resolve()
        if inside(home, p):
            continue            # a prefix that covers HOME is never allowed
        allow.append(f"(subpath {_q(p)})")
    secrets_ = " ".join(f'#"{r}"' for r in SECRET_REGEX)
    return "\n".join([
        "(version 1)", "(allow default)", "(deny network-outbound)", "(deny network-inbound)",
        "(deny lsopen)", "(deny appleevent-send)",
        # all Mach lookups are denied, then only MACH_ALLOWED is let back in; with cfprefsd closed a
        # preferences call falls back to reading the plist files, which the file-read deny covers
        "(deny mach-lookup)",
        "(allow mach-lookup " + " ".join(f'(global-name "{n}")' for n, _ in MACH_ALLOWED) + ")",
        "(deny user-preference-read)", "(deny user-preference-write)",
        "(deny file-read-data)",
        '(allow file-read-data (literal "/") ' + " ".join(allow) + ")",
        # metadata too: a lookup then finds nothing instead of failing on a permission error
        f'(deny file-read-data (subpath {_q(run / "copy" / ".git")}))',
        f"(deny file-read-data (regex {secrets_}))",
        f"(deny file-read-metadata (regex {secrets_}))",
        "(deny file-write*)",
        f'(allow file-write* (subpath {_q(run / "out")}) (literal "/dev/null"))',
        # out/ itself cannot be removed, renamed or replaced by a link: the parent never follows one
        f'(deny file-write* (literal {_q(run / "out")}))',
    ])


def wrap_argv(profile, argv):
    return [SANDBOX_EXEC, "-p", profile, *argv]


def sandbox_present():
    return sys.platform == "darwin" and os.access(SANDBOX_EXEC, os.X_OK)


def build_env(run_dir, pythonpath=None):
    """Allow-list environment: nothing from the caller but PATH and LANG."""
    out = str(Path(run_dir).resolve() / "out")
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LANG": os.environ.get("LANG", "C.UTF-8"),
           "HOME": out, "TMPDIR": out, "PYTHONDONTWRITEBYTECODE": "1"}
    if pythonpath:
        env["PYTHONPATH"] = pythonpath
    return env


def folder_fd(folder, make=False):
    """An fd of `folder`, never opened through a link at its last part; made (0700) first when `make`.

    The folders above it are the run folder, which callers resolve and check before any write."""
    if make:
        try:
            os.mkdir(folder, 0o700)
        except FileExistsError:
            pass                                    # a link stays a link: the open below refuses it
    try:
        return os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as e:
        raise SandboxError(f"{folder} is a link or not a folder: {e.strerror}") from None


def read_file(path):
    """The bytes of regular file `path`, None when it is missing; SandboxError for a link or any other object."""
    path = Path(path)
    dfd = folder_fd(path.parent)
    try:
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dfd)
    except FileNotFoundError:
        return None
    except OSError as e:
        raise SandboxError(f"{path} cannot be read (a link?): {e.strerror}") from None
    finally:
        os.close(dfd)
    with os.fdopen(fd, "rb") as fh:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise SandboxError(f"{path} is not a regular file")
        return fh.read()


def create_new(path, data, dfd=None):
    """Write `data` to a new file `path`: an object already there, a link too, is a FileExistsError."""
    path = Path(path)
    own = dfd is None
    dfd = folder_fd(path.parent) if own else dfd
    try:
        fd = os.open(path.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600,  # path-contained: bare name in folder_fd
                     dir_fd=dfd)  # single-writer: O_EXCL, one creator wins
    finally:
        if own:
            os.close(dfd)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)


def write_file(path, data):
    """Replace `path` with `data` atomically: a new file beside it, renamed over it. A link at `path` is
    replaced, never followed."""
    path = Path(path)
    dfd = folder_fd(path.parent)
    tmp = f".{path.name}.{uuid.uuid4().hex}"
    try:
        create_new(path.parent / tmp, data, dfd)
        os.replace(tmp, path.name, src_dir_fd=dfd, dst_dir_fd=dfd)  # single-writer: atomic replace of own temp
    finally:
        os.close(dfd)


def unlink_in_dir(folder, name):
    """Remove folder/name (missing is fine) without following a link at the folder or the name.

    out/ is the one folder a test may write; the unsandboxed parent must never walk through a link a test
    left there. SandboxError when `folder` is a link or not a folder, or `name` cannot be removed (a folder)."""
    fd = folder_fd(folder)
    try:
        os.unlink(name, dir_fd=fd)
    except FileNotFoundError:
        pass
    except OSError as e:
        raise SandboxError(f"{name} in {folder} cannot be removed: {e.strerror}") from None
    finally:
        os.close(fd)


def run_proc(argv, cwd, env, timeout, log):
    """Run argv in its own process group; (returncode, timed_out). The group is killed at the end.

    The log lives outside out/ (the one folder a test can write); its folder and the log itself are never
    followed through a link (SandboxError)."""
    log = Path(log)
    dfd = folder_fd(log.parent, make=True)
    try:
        try:
            os.unlink(log.name, dir_fd=dfd)
        except FileNotFoundError:
            pass
        fd = os.open(log.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600,  # path-contained: bare name in folder_fd
                     dir_fd=dfd)  # single-writer: O_EXCL log of one attempt
    finally:
        os.close(dfd)
    with os.fdopen(fd, "wb") as fh:
        proc = subprocess.Popen(argv, cwd=cwd, env=env, stdout=fh, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, start_new_session=True)
        timed_out = False
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
        finally:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            proc.wait()
    return (None if timed_out else proc.returncode), timed_out


_CANARY = r"""
import json, os, socket, sys
a = json.loads(sys.argv[1]); r = {}
def t(k, f):
    try:
        f(); r[k] = "ok"
    except PermissionError:
        r[k] = "refused"
    except Exception as e:
        r[k] = type(e).__name__
def conn():
    s = socket.socket(); s.settimeout(5); s.connect(("127.0.0.1", a["port"])); s.close()
t("connect", conn)
def bind():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); s.listen(1); s.close()
t("bind", bind)
def read_tracked():
    for dp, dn, fn in os.walk(a["copy"]):
        dn[:] = [d for d in dn if d != ".git"]
        fn = [f for f in fn if not f.startswith(".") and not f.startswith("id_")]   # skip secret names
        if fn:
            open(os.path.join(dp, fn[0]), "rb").read()
            return
t("read_copy", read_tracked)
for k in ("decoy_home", "decoy_outside", "decoy_env", "read_git"):
    t(k, lambda k=k: open(a[k], "rb").read())
for k in ("write_copy", "write_run", "write_out"):
    t(k, lambda k=k: open(a[k], "wb").write(b"x"))
print(json.dumps(r))
"""
_WANT = {"connect": "refused", "bind": "refused", "decoy_home": "refused", "decoy_outside": "refused", "decoy_env": "refused",
         "read_copy": "ok", "read_git": "refused", "write_copy": "refused", "write_run": "refused", "write_out": "ok"}


def run_canary(run_dir, profile, wrap):
    """(ok, reason): under `profile`, each forbidden act must be refused and each lawful one work.

    A connect counts as refused only on a permission error; the listener is opened here,
    outside the sandbox, and reached from outside first, so a refusal is not a dead port."""
    run = Path(run_dir).resolve()
    tok = uuid.uuid4().hex[:10]
    made, lst, got, rc, timed_out = [], socket.socket(), None, None, False
    try:
        lst.bind(("127.0.0.1", 0))
        lst.listen(4)
        port = lst.getsockname()[1]
        socket.create_connection(("127.0.0.1", port), timeout=5).close()
        outside = Path(tempfile.mkdtemp(prefix="proof-canary-")).resolve()
        made.append(outside)
        paths = {"decoy_home": Path.home().resolve() / f".proof-canary-{tok}", "decoy_outside": outside / "decoy",
                 "decoy_env": run / ".env", "read_git": run / "copy" / ".git" / "HEAD", "copy": run / "copy",
                 "write_copy": run / "copy" / f".canary-{tok}", "write_run": run / f".canary-{tok}",
                 "write_out": run / "out" / f"canary-{tok}"}
        made += [paths[k] for k in ("write_copy", "write_run", "write_out")]
        for k in ("decoy_home", "decoy_outside", "decoy_env"):
            create_new(paths[k], b"decoy")          # never through a link, never over a file already there
            made.append(paths[k])
        args = json.dumps({"port": port, **{k: str(v) for k, v in paths.items()}})
        rc, timed_out = run_proc(wrap(profile, [os.path.realpath(sys.executable), "-I", "-c", _CANARY, args]),
                                 run / "copy", build_env(run), 60, run / "logs" / "canary.log")
        lines = (read_file(run / "logs" / "canary.log") or b"").decode(errors="replace").strip().split("\n")
        got = json.loads(lines[-1]) if rc == 0 and lines else None
    except (OSError, ValueError) as e:
        return False, f"canary could not run: {e}"
    finally:
        lst.close()
        for p in made:
            if p == outside:
                shutil.rmtree(p, ignore_errors=True)
            else:
                try:
                    unlink_in_dir(p.parent, p.name)
                except SandboxError:
                    pass            # a linked out/ is left alone, never followed
    if got is None:
        return False, f"canary did not report (exit {rc}, timed out {timed_out})"
    bad = [f"{k}={got.get(k)}" for k, v in _WANT.items() if got.get(k) != v]
    return (False, "canary got through or failed: " + ", ".join(bad)) if bad else (True, "")


@dataclass
class Sandbox:
    ok: bool
    reason: str
    profile: str = ""
    network_blocked: bool = False

    def wrap(self, argv):
        return wrap_argv(self.profile, argv)


def make_sandbox(run_dir, repo, read_dirs, prefixes):
    """A Sandbox whose canary passed, or one with ok False and the reason; never a silent pass."""
    if not sandbox_present():
        return Sandbox(False, "no sandbox: sandbox-exec is not available on this host")
    repo_real = Path(repo).resolve()
    for f in FIXED_READ:
        if inside(repo_real, Path(f)):
            return Sandbox(False, f"the target lies under {f}, which every test may read")
    try:
        prof = build_profile(run_dir, read_dirs, [check_prefix(p, repo_real) for p in [sys.base_prefix, *prefixes]])
    except SandboxError as e:
        return Sandbox(False, str(e))
    ok, why = run_canary(run_dir, prof, wrap_argv)
    return Sandbox(ok, why, prof, network_blocked=ok)
