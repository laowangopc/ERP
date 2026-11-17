"""Test-only isolated inputs/outputs; never imports product code or historical drivers."""
from hashlib import sha256
import os
from pathlib import Path
import stat

_GOLDEN_SHA256 = 'bfd01347417b4b0c49a272a13c82bd71342334bc785b998908aaba904c596585'
_GOLDEN_BYTES = 35989


def _ordinary(path, *, directory):
    assert path.is_absolute(), str(path)
    for item in (path, *path.parents):
        info = item.lstat()
        assert not item.is_symlink() and not getattr(info, 'st_file_attributes', 0) & 0x400, str(item)
        assert stat.S_ISDIR(info.st_mode) if item != path or directory else stat.S_ISREG(info.st_mode), str(item)
    return path


def observation_root():
    run = Path(os.environ['PRJ002_CORRECTION_RUN_ROOT'])
    base = Path(os.environ.get('PRJ002_TEST_RUNTIME_BASE','D:/CodexRuntime/function-agents-integration'))
    assert run.is_absolute() and run.is_relative_to(base) and run != base, str(run)
    _ordinary(run, directory=True)
    root = Path(os.environ['PRJ002_GAP_OBSERVATIONS'])
    assert root == run / 'observations', str(root)
    return _ordinary(root, directory=True)


def golden_zip():
    path = _ordinary(Path(os.environ['PRJ002_CORRECTION_GOLDEN_ZIP']), directory=False)
    assert path.stat().st_size == _GOLDEN_BYTES, str(path)
    assert sha256(path.read_bytes()).hexdigest() == _GOLDEN_SHA256, str(path)
    return path
