"""Select the sealed release's current finance source without changing its baseline.

The outer manifest pin comes from the installation supervisor. Merely finding
a neighbouring source directory is never permission to execute it.
"""
from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import sys


PREFIX = "projects/PRJ-202608-006/source/finance-receipts/app/"
MAX_MANIFEST_BYTES = 8_000_000
MAX_SOURCE_BYTES = 50_000_000
MAX_FILE_BYTES = 10_000_000
MAX_SOURCE_FILES = 5_000
REQUIRED = frozenset({
    "alembic.ini", "pyproject.toml", "migrations/env.py",
    "migrations/versions/0004_monthly_handovers.py",
    "migrations/versions/0005_receipt_adjustments.py",
    "src/finance_receipts/__init__.py",
    "src/finance_receipts/runtime/service.py",
    "src/finance_receipts/providers/siliconflow_ocr.py",
    "src/finance_receipts/providers/amount_evidence.py",
    "src/finance_receipts/api/routes_handover.py",
})


def _digest(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _path(value):
    if not isinstance(value, str) or not value or "\\" in value or ":" in value:
        raise ValueError("invalid finance source manifest path")
    path = PurePosixPath(value)
    if path.is_absolute() or path.as_posix() != value or any(p in {".", ".."} for p in path.parts):
        raise ValueError("invalid finance source manifest path")
    if any(p.endswith((".", " ")) or any(ord(c) < 32 for c in p) for p in path.parts):
        raise ValueError("invalid finance source manifest path")
    return path


def _ordinary(path, *, directory=False):
    path = Path(os.path.abspath(path))
    for parent in (path, *path.parents):
        info = parent.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError("linked finance source path refused")
        if parent != path and not stat.S_ISDIR(info.st_mode):
            raise ValueError("invalid finance source parent")
    info = path.lstat()
    if directory:
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError("finance source directory required")
    elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("ordinary single-link finance source file required")
    return info


def _read(path, limit):
    before = _ordinary(path)
    if before.st_size > limit:
        raise ValueError("finance source file exceeds verification limit")
    with path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        if (opened.st_dev, opened.st_ino, opened.st_size, opened.st_nlink) != (
                before.st_dev, before.st_ino, before.st_size, 1):
            raise ValueError("finance source changed during verification")
        raw = stream.read(limit + 1)
    after = _ordinary(path)
    if len(raw) != before.st_size or (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns) != (
            before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns):
        raise ValueError("finance source changed during verification")
    return raw


def _object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate finance manifest key")
        value[key] = item
    return value


def _invalid_constant(value):
    raise ValueError("invalid finance manifest constant")


def _inventory(root):
    pending, found, total = [root], set(), 0
    while pending:
        directory = pending.pop()
        _ordinary(directory, directory=True)
        with os.scandir(directory) as entries:
            for entry in entries:
                path = Path(entry.path)
                info = entry.stat(follow_symlinks=False)
                if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                    raise ValueError("linked finance source path refused")
                if stat.S_ISDIR(info.st_mode):
                    pending.append(path)
                else:
                    _ordinary(path)
                    name = path.relative_to(root).as_posix()
                    _path(name)
                    found.add(name)
                    total += info.st_size
                    if len(found) > MAX_SOURCE_FILES or total > MAX_SOURCE_BYTES:
                        raise ValueError("finance source exceeds verification limit")
    return found


def select_finance_source(finance, manifest_sha256=None):
    """Return verified current app/src, or None for an explicit bare legacy payload."""
    finance = Path(os.path.abspath(finance))
    _ordinary(finance, directory=True)
    release = finance.parent
    app = release / PREFIX
    manifest_path = release / "integration-manifest.json"
    if not os.path.lexists(manifest_path):
        if manifest_sha256 is not None or os.path.lexists(app):
            raise ValueError("finance release manifest missing; source downgrade refused")
        return None
    if finance.name != "finance" or not _digest(manifest_sha256):
        raise ValueError("trusted finance release manifest pin required")
    raw = _read(manifest_path, MAX_MANIFEST_BYTES)
    if sha256(raw).hexdigest() != manifest_sha256:
        raise ValueError("finance release manifest pin mismatch")
    try:
        value = json.loads(raw, object_pairs_hook=_object, parse_constant=_invalid_constant)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as error:
        raise ValueError("invalid finance release manifest") from error
    if not isinstance(value, dict) or value.get("schema") != "function-lab-package/1":
        raise ValueError("invalid finance release manifest schema")
    if "source_snapshot_sha256" not in value:
        # Historical Git-based packages contained selected .py files only.
        # They cannot pretend to be a complete, activatable app snapshot.
        if os.path.lexists(app / "alembic.ini") or os.path.lexists(app / "migrations"):
            raise ValueError("finance source snapshot binding missing; downgrade refused")
        return None
    if not _digest(value["source_snapshot_sha256"]):
        raise ValueError("invalid finance source snapshot binding")
    sources, files = value.get("source_sha256"), value.get("files")
    if not isinstance(sources, dict) or not 1 <= len(sources) <= MAX_SOURCE_FILES:
        raise ValueError("invalid finance source snapshot inventory")
    if not isinstance(files, dict) or not 1 <= len(files) <= 20_000:
        raise ValueError("invalid finance release file inventory")
    expected, folded = {}, set()
    for name, digest in sources.items():
        _path(name)
        if not _digest(digest):
            raise ValueError("invalid finance source digest")
        if not name.startswith(PREFIX):
            continue
        relative = name[len(PREFIX):]
        _path(relative)
        if relative.casefold() in folded:
            raise ValueError("ambiguous finance source path")
        folded.add(relative.casefold())
        row = files.get(name)
        if not isinstance(row, dict) or type(row.get("size")) is not int or not 0 <= row["size"] <= MAX_FILE_BYTES:
            raise ValueError("invalid finance source size")
        if row.get("sha256") != digest:
            raise ValueError("finance source inventories disagree")
        expected[relative] = row
    if not REQUIRED <= expected.keys():
        raise ValueError("required current finance source missing")
    # The release inventory must not smuggle in app files omitted from its
    # source snapshot, even if those files otherwise have valid hashes.
    app_files = {name[len(PREFIX):] for name in files if isinstance(name, str) and name.startswith(PREFIX)}
    if app_files != expected.keys():
        raise ValueError("finance source inventories disagree")
    _ordinary(app, directory=True)
    if _inventory(app) != expected.keys():
        raise ValueError("finance source tree differs from sealed snapshot")
    for relative, row in expected.items():
        content = _read(app / relative, MAX_FILE_BYTES)
        if len(content) != row["size"] or sha256(content).hexdigest() != row["sha256"]:
            raise ValueError("finance source verification failed")
    return app / "src"


def activate_finance_source(source):
    """Never mix modules already imported from a different finance generation."""
    source = Path(os.path.abspath(source))
    _ordinary(source, directory=True)
    for name, module in tuple(sys.modules.items()):
        if name != "finance_receipts" and not name.startswith("finance_receipts."):
            continue
        filename = getattr(module, "__file__", None)
        if not filename or not Path(os.path.abspath(filename)).is_relative_to(source):
            raise ValueError("different finance source generation already imported")
        _ordinary(Path(filename))
        paths = getattr(module, "__path__", ())
        if any(not Path(os.path.abspath(path)).is_relative_to(source) for path in paths):
            raise ValueError("different finance source generation already imported")
    sys.path.insert(0, str(source))


def verify_offline_replay(finance, manifest_sha256):
    """Current replay assets must be sealed byte-identical copies of the baseline."""
    finance = Path(os.path.abspath(finance))
    release = finance.parent
    raw = _read(release / 'integration-manifest.json', MAX_MANIFEST_BYTES)
    if not _digest(manifest_sha256) or sha256(raw).hexdigest() != manifest_sha256:
        raise ValueError('offline replay release pin mismatch')
    value = json.loads(raw, object_pairs_hook=_object, parse_constant=_invalid_constant)
    files = value.get('files') if isinstance(value, dict) else None
    if not isinstance(files, dict):
        raise ValueError('offline replay inventory missing')
    original = finance / 'fixtures'
    target = release / 'projects/PRJ-202608-006/source/finance-receipts/fixtures'
    expected = _inventory(original)
    if 'manifest.json' not in expected or _inventory(target) != expected:
        raise ValueError('offline replay assets missing or unregistered')
    for relative in expected:
        frozen = _read(original / relative, MAX_FILE_BYTES)
        actual = _read(target / relative, MAX_FILE_BYTES)
        row = dict(size=len(frozen), sha256=sha256(frozen).hexdigest())
        old_name = 'finance/fixtures/' + relative
        new_name = 'projects/PRJ-202608-006/source/finance-receipts/fixtures/' + relative
        if actual != frozen or files.get(old_name) != row or files.get(new_name) != row:
            raise ValueError('offline replay assets differ from sealed baseline')
    return target


def require_offline_root(root):
    """An offline child can use only its existing, explicitly synthetic owner."""
    root = Path(os.path.abspath(root))
    owner = root.parent
    allowed = Path("D:/CodexRuntime").absolute()
    if root.name != "finance" or owner in {allowed, allowed / "function-agents-integration"} or not owner.is_relative_to(allowed):
        raise ValueError("offline finance requires a dedicated synthetic owner")
    _ordinary(owner, directory=True)
    if os.path.lexists(owner / "REAL_DATA") or os.path.lexists(root / "REAL_DATA"):
        raise ValueError("offline finance refuses real data")
    marker = owner / "SYNTHETIC_ONLY"
    if _read(marker, 128) != b"function-agents-integration/1\n":
        raise ValueError("offline finance synthetic marker invalid")
    if os.path.lexists(root):
        _ordinary(root, directory=True)
    return root
