"""Plan Board: cross-repo meta-planner data model, discovery, and collector."""

from .collect import DEFAULT_CACHE_PATH, collect_board, collect_plan_copy
from .discover import (
    DEFAULT_CONFIG_PATH,
    DEFAULT_ROOTS,
    DiscoveredCopy,
    PlanGroup,
    discover_workspace,
    load_board_config,
    normalize_repo_id,
    resolve_common_dir,
)
from .model import (
    LIFECYCLE_PRECEDENCE,
    BoardSnapshot,
    ConflictEdge,
    HardeningInfo,
    LandInfo,
    LifecycleState,
    PlanRecord,
    RepoInfo,
    WaveGroup,
    lifecycle_rank,
    to_deterministic_json,
)

__all__ = [
    "BoardSnapshot",
    "ConflictEdge",
    "DEFAULT_CACHE_PATH",
    "DEFAULT_CONFIG_PATH",
    "DEFAULT_ROOTS",
    "DiscoveredCopy",
    "HardeningInfo",
    "LIFECYCLE_PRECEDENCE",
    "LandInfo",
    "LifecycleState",
    "PlanGroup",
    "PlanRecord",
    "RepoInfo",
    "WaveGroup",
    "collect_board",
    "collect_plan_copy",
    "discover_workspace",
    "lifecycle_rank",
    "load_board_config",
    "normalize_repo_id",
    "resolve_common_dir",
    "to_deterministic_json",
]
