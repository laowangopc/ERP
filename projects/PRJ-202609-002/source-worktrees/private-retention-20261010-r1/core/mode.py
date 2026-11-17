"""Explicit data identity. Test data is never promoted by changing a flag."""
from pathlib import Path
from .store import safe_root

MARKERS = {"synthetic-only": ("SYNTHETIC_ONLY", "function-agents-integration/1\n"),
           "production": ("REAL_DATA", "function-agents-real-data/1\n")}


def data_root(path, mode, *, initialize=False):
    if mode not in MARKERS:
        raise ValueError("unknown data mode")
    path = Path(path).absolute()
    # safe_root validates ancestors before any writes.
    root = safe_root(path)
    name, content = MARKERS[mode]
    marker = root / name
    for other, _ in MARKERS.values():
        if other != name and (root / other).exists():
            raise ValueError("test and real data cannot share a directory")
    if initialize and not marker.exists():
        if any(root.iterdir()):
            raise ValueError("refusing to adopt a nonempty unmarked directory")
        with marker.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(content)
    if not marker.is_file() or marker.is_symlink() or marker.stat().st_nlink != 1 or marker.read_text(encoding="utf-8") != content:
        raise ValueError("data mode marker missing or invalid")
    return root
