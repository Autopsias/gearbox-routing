# Disk Cleanup Targets, Native Pruners, and Safety Rules

## Contents
- [Two-axis classification](#two-axis-classification)
- [Container and VM runtimes](#container-and-vm-runtimes)
- [Package and developer caches](#package-and-developer-caches)
- [Project build outputs and markers](#project-build-outputs-and-markers)
- [Git worktrees and unregistered folders](#git-worktrees-and-unregistered-folders)
- [Cloud-backed media and cold archives](#cloud-backed-media-and-cold-archives)
- [Protected and opt-in roots](#protected-and-opt-in-roots)
- [Sources](#sources)

## Two-axis classification

Never rank cleanup candidates by size alone. Classify every directory on two dimensions before
putting it on a decision card:

| Class | Statefulness | Rebuild cost | Default policy |
|---|---|---|---|
| **Disposable cache** | Derived download/index cache | Fast or on-demand | Candidate; use native pruner first |
| **Rebuildable output** | Local build/env output | Recompile or reinstall time | Candidate on inactive projects/worktrees with marker proof |
| **Expensive redownload** | Derived weights, browsers, SDKs | Multi-GB fetch (`huggingface`, `fastembed`, `ms-playwright`, toolchains) | Keep by default; separate opt-in row naming download cost |
| **Stateful / protected** | Databases, volumes, transcripts, cloud stubs, credentials, app state | Irreplaceable or destructive | Never offer unless owner explicitly asks for that named target |

## Container and VM runtimes

Container runtimes store images, containers, build cache, and **volumes** inside one sparse VM disk
image. Deleting the disk file destroys every database volume inside it.

| Runtime | Host disk path | Reclaim procedure |
|---|---|---|
| **Colima (`vz` or `qemu`)** | `~/.colima/_lima/_disks/<profile>/datadisk` | 1. Inspect `docker ps` and `docker system df`.<br>2. Prune build cache (`docker builder prune -f`) and unused images (`docker image prune -a -f`, or by tag when CI runs). **Never pass `--volumes`.**<br>3. Run `colima ssh -p <profile> -- sudo fstrim -av` (omit `-p` for `default`) so the sparse `datadisk` punches holes on APFS. |
| **Docker Desktop** | `~/Library/Containers/com.docker.docker/Data/vms/0/data/Docker.raw` | `docker builder prune -f` and `docker image prune -a -f` (never `--volumes`). `Docker.raw` punches holes automatically within seconds. |
| **OrbStack** | `~/Library/Group Containers/HUAQ24HBR6.dev.orbstack/data/data.img.raw` | Same Docker prune commands; OrbStack releases sparse blocks automatically within ~2 minutes. |
| **Lima** | `~/.lima/<instance>/diffdisk` or `disk` | Clean inside guest, then `limactl shell <instance> -- sudo fstrim -av`; `limactl prune` clears download cache. |

- Check stopped containers (`docker ps -a --filter status=exited`) before running `docker system prune`:
  `system prune` deletes stopped containers and any unexported files written inside them.
- If abandoning an unused Colima profile completely (owner-approved), `colima delete <profile>` leaves
  the data disk behind; `colima delete <profile> --data` removes it.

## Package and developer caches

Ask each tool for its cache path and prefer its native maintenance command over `rm -rf`:

| Tool | Inspect / path | Safe cleanup command | Caveat |
|---|---|---|---|
| **uv** (`~/.cache/uv`, custom `UV_CACHE_DIR` such as `~/.cache/uv-shared`) | `uv cache dir`; check `lsof <dir>/.lock` | `uv cache prune` (unused entries) or `UV_CACHE_DIR=<dir> uv cache prune`; `uv cache clean` empties all | Live `uvx` MCP servers hold `.lock` and make `uv cache` wait 5 min (`UV_LOCK_TIMEOUT`). APFS `clonefile` shares blocks with live `.venv`s, so freed GB is often well below `du`. |
| **pip** (`~/Library/Caches/pip`) | `python3 -m pip cache dir` | `python3 -m pip cache purge` | Re-downloads wheels on next non-uv `pip install`. |
| **npm & npx** (`~/.npm`) | `npm config get cache`; check `_cacache` and `_npx` | `npm cache verify` (gentle) or `npm cache clean --force`; `~/.npm/_npx` holds `npx` MCP/CLI environments | Deleting `_npx` while an `npx` MCP server runs can break active calls; check `pgrep -f npx` (or `lsof +D ~/.npm/_npx` with a 10 s timeout) first. `npm cache clean` never touches `_npx`, which held 2.9 of 3.1 GB: count only `_cacache` as its gain. |
| **trivy** (`~/Library/Caches/trivy`) | `du -sh ~/Library/Caches/trivy` | `trivy clean --all` | Offer it only when no scan runs on this Mac: the 1.8 GB database came back 4 minutes after a clean. |
| **pnpm** (`~/Library/pnpm/store`, `~/.pnpm-store`) | `pnpm store path` | `pnpm store prune` | Removes only unreferenced packages; cloned/hardlinked packages in active `node_modules` free 0 B until both go. |
| **Homebrew** (`~/Library/Caches/Homebrew`, `/opt/homebrew/Cellar`) | `brew cleanup -n` (dry-run preview) | `brew cleanup --prune=all` | Also removes old installed formula versions under `/opt/homebrew`, not only downloads. |
| **pre-commit** (`~/.cache/pre-commit`) | `du -sh ~/.cache/pre-commit` | `pre-commit gc` (removes unused hook repos; `pre-commit clean` wipes all) | Prefer `pre-commit gc` so active repo hooks do not rebuild on next commit. |
| **Cargo / Rust** (`~/.cargo/registry`, `~/.rustup`) | `du -sh ~/.cargo/registry ~/.rustup` | Remove `~/.cargo/registry/cache` (`cargo-cache` if installed); keep active toolchain in `rustup toolchain list` | Re-fetches crate archives on next build. |
| **Go** (`~/Library/Caches/go-build`, `~/go/pkg/mod`) | `go env GOCACHE GOMODCACHE` | `go clean -cache`; `go clean -modcache` (handles read-only perms) | `-modcache` re-downloads all Go modules. |
| **Xcode** (`~/Library/Developer/Xcode/DerivedData`, `CoreSimulator`) | `xcrun simctl list devices` | Quit Xcode before clearing `DerivedData/*`; `xcrun simctl delete unavailable` for orphaned simulators | Never `rm -rf CoreSimulator` directly; let `simctl` manage simulator state. Keep `Archives` opt-in. |
| **App caches** (`~/Library/Caches/<bundle-or-tool>`) | `du -sh ~/Library/Caches/*` | Quit app / confirm `pgrep` (and a 10 s-bounded `lsof +D <dir>` only on small dirs) is empty, then remove exact `<dir>` (or `/usr/bin/trash <dir>`) | Never glob `~/Library/Caches/*` or run unbounded `lsof +D` on multi-thousand-file caches under load. Leave `ms-playwright` (~1 GB) unless browser re-download is accepted. |
| **Stale app updaters** (`~/Library/Caches/*-updater`, `*.ShipIt`, `com.docker.install`) | Check owning app is not mid-update (`pgrep` / 10 s-bounded `lsof +D`) | Remove exact updater cache directory | Pure staged update payloads; safe once idle. |

## Project build outputs and markers

Never delete a directory by name alone (`env/`, `build/`, `dist/`, `out/` can hold source, configs,
or unversioned experiment results — a 7.8 GB `build/` folder next to `.xcodeproj` held irreplaceable
`.jsonl` outputs once). Require both an inactivity check and a sibling/child marker:

- **Python virtualenvs (`.venv`, `venv`)**: must contain `pyvenv.cfg`, have no open files (`lsof +D`),
  and belong to an inactive checkout. Keep primary repo `.venv` / `.venv-ci` used by active hooks.
- **Node dependencies (`node_modules`)**: must sit directly beside `package.json` on an inactive project.
- **Rust / Maven `target/`**: must sit directly beside `Cargo.toml` or `pom.xml` (`cargo clean`).
- **Framework caches (`.next/cache`, `.turbo`, `.vite`, `.parcel-cache`, `.pytest_cache`, `.mypy_cache`, `.ruff_cache`)**:
  safe when no dev server or test runner is active in that checkout.
- **Ambiguous outputs (`dist/`, `build/`, `out/`, `_evidence/`, `_workspace/`)**: **report-only by
  default**. Never offer for deletion unless `git check-ignore` confirms ignored status AND you
  inspect contents to verify no unversioned data/artifacts live inside.

## Git worktrees and unregistered folders

Stale plan and agent worktrees each carry their own `.venv` / `node_modules` / caches (1–2.5 GB per
worktree) and caused both the 2026-10-20 and 2026-11-08 disk-full incidents.

1. **Registered git worktrees:** Run `python3 ~/.claude/scripts/worktree_report.py --repo <repo>`
   (or invoke `/repo-tidy` for full branch + plan-sweep cleanup). It verifies clean status, merged
   or pushed commits, mtime age, `LAND_NOTICE.txt` for locked plans, rebuildable-only ignored files,
   and `lsof +D` open-file checks, writing a recovery SHA manifest before `git worktree remove`.
   `--apply` also deletes the repo's merged local branches (tip already on the default remote
   branch). Name that count in the decision card before you apply (2026-12-09: 71 branches).
2. **Unregistered directories inside `<repo>/.plan-worktrees/` or `<repo>/.claude/worktrees/`:**
   `worktree_report.py` only sees paths in `git worktree list --porcelain`. Directories left behind
   after `git worktree prune` or failed runs appear under `Unregistered worktree dirs` in
   `disk_snapshot.py`. Before offering one for removal, inspect it directly: check `lsof +D`, recent
   mtime (<7 days), whether `.git` exists inside, and whether any non-rebuildable file sits inside.
3. **Agent scratchpads (`/private/tmp/claude-<uid>`, `~/.codex/sessions`):** Owned by
   `~/.claude/scripts/agent_janitor.py` (`prune --dry-run`); check `/janitor-status` rather than
   sweeping `/private/tmp` by hand.

## Cloud-backed media and cold archives

When a local media or archive directory mirrors S3 or external storage (for example,
a media folder that a nightly job copies to S3):

- Check the archive script/manifest first to distinguish **archived** folders from
  folders that the job never uploads. Keep the second kind.
- Before deleting a local master or work folder outside its normal retention script, verify the
  remote object exists in the bucket, nothing changed locally after upload (`mtime`/`ctime`), and no
  process has files open inside. Temp scratch (`tmp/`) still gets an `lsof +D` and mtime check.

## Protected and opt-in roots

Never include these in standard cleanup options; surface their sizes for awareness only:

- **Cloud sync mounts (`~/Library/CloudStorage`, `~/OneDrive*`, `~/Library/Mobile Documents`)**:
  online-only files use ~0 local bytes; `rm` propagates cloud deletion across devices. To free
  hydrated local copies, use Finder's *Free Up Space* / *Remove Download*, never `rm`.
- **System & Apple CacheDelete paths (`/System`, `/Library/Caches`, `/private/var/folders`, APFS snapshots)**:
  managed by macOS `deleted`. Local Time Machine snapshots (`tmutil listlocalsnapshots /`) are
  purged on demand; only suggest `tmutil thinlocalsnapshots / <bytes> 4` if a huge stale snapshot
  refuses automatic purge.
- **Eval & session stores (`~/.gearbox-state`, `~/.claude/projects`, `~/Library/Application Support/Claude`)**:
  `~/.gearbox-state/archive` feeds the Gearbox eval miner, and its nightly job already compresses transcripts (also in the live stores)
  idle for 2 days. The janitor already removes `~/.gearbox-state/worktree-venvs` folders of plans with a
  merged pull request, recorded or found by the plan branch, once nothing inside changed for 2 days
  (`python3 ~/.claude/skills/plan-execute/scripts/plan_teardown.py --prune-merged-uv` lists them in about 2 minutes),
  so a just-merged plan that still holds many GB is expected. Also, `run.py plan` removes the
  `worker` and `worker-cache` folders of each finished session. When one plan still holds many GB, check its
  sessions with `run.py status <plan dir>`; for finished ones, offer those two folders and keep `gate`. `~/.claude/projects` holds session transcripts and
  project memory; `Claude/vm_bundles` holds Claude Desktop's VM image. Touch only on explicit owner
  request naming the exact subfolder (such as old `~/.gearbox-state/sweep-*` runs).
- **Personal & credential data (`~/Library/Mail`, `Messages`, `Keychains`, `~/.ssh`, `~/.aws`, `~/Pictures`, `~/Movies`, `~/Documents`)**:
  strict hands-off.
- **`~/.Trash`**: moving files to Trash via `/usr/bin/trash` keeps them recoverable, **but frees
  zero APFS container bytes until Trash is emptied**. Never empty `~/.Trash` without explicit
  confirmation after listing item count and size.

## Sources

- Howard Oakley (Eclectic Light Company), *Aren't snapshots purgeable?* & *Where does macOS get its volume free space figures from?* — `CacheDelete` (`deleted`), APFS snapshots, why Finder lags `diskutil`.
- Emmanuel Tsouris, *What's Taking Up All the Space on My Developer Mac?* (2026-10-15, `looselydecoupled.com`) — `Container Free Space` vs `df -h` GiB, `uv` `.lock` contention with `uvx` MCP servers, native pruners vs `rm`.
- Evgenii Konev, *Where a developer's disk space goes (macOS)* (2026-10-17, `SmartAndPoint/DeepDriveCleaner-projectstore`) — APFS `clonefile` (`ATTR_CMNEXT_PRIVATESIZE`), build-folder marker rules, 7.8 GB `build/` experiment-data counterexample.
- Jake Marsh, *Why du Overcounts On APFS* (2026-11-13, `deallocatedobjects.com`) — `clonefile()` shared blocks in `node_modules` and Chromium `code_sign_clone`.
- Zofle, *Colima, OrbStack, Lima and Docker Desktop on a Mac* (2026-11-22, `zofle.com`) — measured sparse-image hole-punching; why Colima `datadisk` requires `fstrim -av`.
- Open-source macOS developer cleaners reviewed via Exa: `daymade/claude-code-skills` (`macos-cleaner`), `jutsustudio/mac-dev-cleanup`, `tuanle96/devclean`, `psicomante/hanky`.
