"""Test-only explicit paths and pinned readers; no product or historical runner imports."""
from hashlib import sha256
import os
from pathlib import Path
import stat

_RUNTIME_BASE = Path(os.environ.get('PRJ002_TEST_RUNTIME_BASE','D:/CodexRuntime/function-agents-integration'))
_LEGACY_SHA256 = '55a6f611db3deacc9e0945d737bf22c329e4dc338dc6995e4b66d6652ac3df0e'
_RUNNER_SHA256 = '18f8ada9d5778f525598685b9c7e8e1525b1468d5e1a921a4dbfb4bbb5a41603'


def _ordinary(path, *, directory=False):
    assert path.is_absolute(), str(path)
    for current in (path, *path.parents):
        info = current.lstat()
        assert not current.is_symlink() and not getattr(info, 'st_file_attributes', 0) & 0x400, str(current)
        assert stat.S_ISDIR(info.st_mode) if current != path or directory else stat.S_ISREG(info.st_mode), str(current)
    return path


def _runtime(name):
    root = Path(os.environ[name])
    assert root.is_absolute() and root.is_relative_to(_RUNTIME_BASE) and root != _RUNTIME_BASE, str(root)
    return _ordinary(root, directory=True)


def _pinned(path, digest, *, size=None):
    _ordinary(path)
    assert len(digest) == 64 and all(c in '0123456789abcdef' for c in digest)
    if size is not None:
        assert path.stat().st_size == size, str(path)
    assert sha256(path.read_bytes()).hexdigest() == digest, str(path)
    return path


def evidence_file(name, domain):
    assert isinstance(name, str) and name and len(name) <= 128
    assert all(c.isalnum() or c in {'_', '-'} for c in name)
    assert domain in {'admin', 'legal'}
    run = _runtime('PRJ002_ADMIN_LEGAL_RUN_ROOT')
    variable, folder = ('CLOSURE_ADMIN_EVIDENCE', 'admin-evidence') if domain == 'admin' else (
        'CLOSURE_LEGAL_OBSERVATIONS', 'legal-observations')
    root = Path(os.environ[variable])
    assert root == run / folder, str(root)
    _ordinary(root, directory=True)
    target = root / (name + '.json')
    assert not target.exists() and not target.is_symlink(), str(target)
    return target


def legacy_documents_source():
    return _pinned(Path(os.environ['PRJ002_LEGAL_LEGACY_DOCUMENTS']), _LEGACY_SHA256, size=14778)


def stock_navigation_command():
    candidate = _runtime('PRJ002_ADMIN_LEGAL_INTEGRATION_ROOT')
    node = _ordinary(Path(os.environ['PRJ002_TEST_NODE_EXECUTABLE']))
    runner = _pinned(Path(__file__).with_name('stock_navigation_runner.js'), _RUNNER_SHA256, size=3125)
    stock = Path(os.environ['PRJ002_TEST_STOCK_SOURCE'])
    app = Path(os.environ['PRJ002_TEST_APP_SOURCE'])
    assert stock == candidate / 'web/stock.js' and app == candidate / 'web/app.js'
    _pinned(stock, os.environ['PRJ002_TEST_STOCK_SOURCE_SHA256'])
    _pinned(app, os.environ['PRJ002_TEST_APP_SOURCE_SHA256'])
    return [str(node), str(runner), str(stock), str(app)]
