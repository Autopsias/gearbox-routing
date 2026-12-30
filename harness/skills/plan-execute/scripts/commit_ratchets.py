"""Staged quality checks and their exact, positive-count violation headers."""

import re


def _header(*titles: str, staged: bool = False) -> re.Pattern[str]:
    names = "|".join(re.escape(title) for title in titles)
    suffix = ", staged" if staged else ""
    return re.compile(rf"^=== (?:{names}) \([1-9][0-9]* BLOCKING{suffix}\) ===$")


QUALITY_RATCHETS = {
    "check_file_sizes": _header("File Size Violations", staged=True),
    "check_function_lengths": _header("Function Length Violations", staged=True),
    "check_complexity": _header("Complexity Violations", staged=True),
    "check_subprocess_results": _header("subprocess.run result never read"),
    "check_shared_append": _header("plain append with no lock"),
    "check_lock_lifecycle": _header("unlocked state rewrite / broken lock lifecycle"),
    "check_path_containment": _header("unguarded derived-path write"),
    "check_bare_noqa": _header("bare # noqa: BLE001 without reason"),
    "check_decode_guard": _header("JSON reader with an unguarded decode", "JSON reader that splits records with splitlines"),
    "check_shell_path_quoting": _header("unquoted shell path or space-split git output"),
}
