"""Natural sort and notebook-grouping helpers.

The naming scheme is explicitly a placeholder (see the build outline doc):
scanning hasn't started, so this relies on scan order within a notebook
file-name prefix, never on page numbers baked into file names.
"""
import re


def natural_sort_key(name: str) -> list:
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", name)]


def group_key(filename: str, rule: str) -> str:
    """`rule` is a project's `grouping_rule`: "prefix" groups by the
    filename with its extension and trailing scan-counter stripped (e.g.
    "journal03_0001.jpg" -> "journal03", matching the scanner's own
    "Scan_0001, Scan_0002..." counter rather than stopping at the first
    digit, which would wrongly split "journal03" into "journal"); "subfolder"
    groups by the scan's parent directory, handled by the caller before this
    is reached (it just returns the directory name it's given).
    """
    if rule == "subfolder":
        return filename
    stem = re.sub(r"\.[^.]+$", "", filename)  # drop extension
    stem = re.sub(r"[_-]\d+$", "", stem)  # drop trailing _0001-style counter
    return stem or filename
