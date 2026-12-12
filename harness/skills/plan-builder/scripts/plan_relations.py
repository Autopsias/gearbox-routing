"""Optional plan-level relations (`target_repos`, `depends_on_plans`) validation and manifest emission."""

import os
from pathlib import Path
import re
import sys

DEFAULT_CONFIG_PATH = Path("~/.gearbox-state/plan-board/config.json")
_IDENT_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]*\Z")
_REPO_ROOT = Path(__file__).resolve().parents[3]


def _load_discover():
    scripts_dir = _REPO_ROOT / "scripts"
    if not (scripts_dir / "plan_board" / "discover.py").is_file():
        return None
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    from plan_board import discover as pb_discover

    return pb_discover


def _require_list(spec, key):
    raw = spec.get(key)
    if raw is not None and (not isinstance(raw, list) or not raw):
        raise ValueError(f"'{key}' must be a non-empty list of strings")
    return raw


def validate_relations(spec):
    """Validate optional top-level `target_repos` and `depends_on_plans` shapes."""
    for key, allow_slash in (("target_repos", False), ("depends_on_plans", True)):
        entries = _require_list(spec, key)
        if entries is None:
            continue
        seen = set()
        for entry in entries:
            if not isinstance(entry, str) or not entry or entry != entry.strip():
                raise ValueError(f"Invalid '{key}' entry {entry!r}: expected non-empty trimmed string")
            parts = entry.split("/") if allow_slash else [entry]
            if len(parts) > 2 or any(not _IDENT_RE.fullmatch(p) for p in parts):
                expect = "'<slug>' or '<repo>/<slug>'" if allow_slash else "repo name or alias"
                raise ValueError(f"Invalid '{key}' entry {entry!r}: expected {expect}")
            norm = (
                (parts[0].lower(), parts[1])
                if len(parts) == 2
                else (parts[0].lower() if not allow_slash else (None, parts[0]))
            )
            if norm in seen:
                raise ValueError(f"Duplicate '{key}' entry: {entry!r}")
            seen.add(norm)


def manifest_relations(spec):
    """Return present relation keys for `gen_manifest` unpacking, or `{}` when omitted."""
    return {
        k: list(spec[k])
        for k in ("target_repos", "depends_on_plans")
        if isinstance(spec.get(k), list) and spec[k]
    }


def _normalize_roots(roots):
    if roots is None:
        return None
    items = [roots] if isinstance(roots, (str, Path)) else list(roots)
    out = []
    for item in items:
        s = str(item)
        parts = [p for p in s.split(",") if p.strip()] if ("," in s and not Path(s).expanduser().exists()) else [s]
        out.extend(p.strip() for p in parts if p.strip())
    return out


def _canonical_repo_root(path, disc=None):
    d = Path(os.path.realpath(path))
    if disc is not None:
        common = disc.resolve_common_dir(d)
        if common is not None and os.path.basename(common) == ".git":
            return os.path.realpath(os.path.dirname(common))
    return str(d)


def resolve_output_identity(out_path, project_root=None):
    """Return `(slug, canonical_primary_repo_root)` for a `build_plan` output path."""
    disc = _load_discover()
    p = Path(out_path)
    plan_dir = p.parent if str(p).endswith(".html") else p
    cur = Path(os.path.realpath(plan_dir))
    for anc in (cur, *cur.parents):
        if (anc / ".git").exists():
            return plan_dir.name, _canonical_repo_root(anc, disc)
    if plan_dir.parent.name == "_plans":
        return plan_dir.name, os.path.realpath(plan_dir.parent.parent)
    if project_root:
        return plan_dir.name, _canonical_repo_root(project_root, disc)
    return plan_dir.name, os.path.realpath(plan_dir.parent)


def validate_self_reference(spec, slug, canonical_primary_repo_root, roots=None, config_path=None):
    """Reject bare or uniquely-resolved repo-qualified self-dependencies."""
    deps = spec.get("depends_on_plans")
    if not isinstance(deps, list) or not deps or not slug:
        return
    canon_self = os.path.realpath(canonical_primary_repo_root) if canonical_primary_repo_root else ""
    disc = None
    repos = []
    aliases = {}
    for ref in deps:
        if not isinstance(ref, str):
            continue
        if "/" not in ref:
            if ref == slug:
                raise ValueError(f"Plan {slug!r} cannot depend on itself ({ref!r})")
            continue
        repo_ref, dep_slug = ref.split("/", 1)
        if dep_slug != slug:
            continue
        if disc is None:
            disc = _load_discover()
            if disc is None:
                continue
            cfg_path = DEFAULT_CONFIG_PATH if config_path is None else Path(config_path)
            config, _ = disc.load_board_config(cfg_path)
            aliases = disc._extract_aliases(config)
            repos, _, _ = disc.discover_workspace(roots=_normalize_roots(roots), config_path=cfg_path)
        target_id = disc.normalize_repo_id(repo_ref, aliases)
        matches = {os.path.realpath(r.canonical_primary_repo_root) for r in repos if r.repo_id == target_id}
        if len(matches) == 1 and next(iter(matches)) == canon_self:
            raise ValueError(f"Plan {slug!r} in {canon_self} cannot depend on itself ({ref!r})")


def validate_for_output(spec, out_path, project_root=None, roots=None, config_path=None):
    """Validate relation shapes and self-dependency for a build output path."""
    validate_relations(spec)
    slug, canon_root = resolve_output_identity(out_path, project_root=project_root)
    validate_self_reference(spec, slug, canon_root, roots=roots, config_path=config_path)
