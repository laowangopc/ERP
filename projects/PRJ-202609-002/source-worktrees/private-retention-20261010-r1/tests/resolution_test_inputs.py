"""L12 test-only ordinary same-version inputs; no required observation env or product import."""
import os
from pathlib import Path
from tests.admin_legal_test_inputs import _ordinary, _pinned

_BASE = Path(os.environ.get('PRJ002_TEST_RUNTIME_BASE','D:/CodexRuntime/function-agents-integration'))
_NODE = 'C:/Users/Xiaoniba/AppData/Local/nvm/v26.11.1/node.exe'
_NODE_SHA256 = 'a619e2e09eb0d50ef4c733d678b4d22689d2afef138cd67fd3fa107b535f8819'
_RUNNERS = {
    'resolution_recheck_ui_runner.js': (4642, '9684d2b0be9cce220094d7fa8069b98c57a9e344545d0f4d72cda2d41a4b020c'),
    'resolution_lifecycle_ui_runner.js': (6042, 'd11ace2514d831b7bcf1479029ba9872845ebd1f444069b6ac65138337161361'),
}


def ui_source():
    # An env override is optional, but cannot redirect the test to a leaf patch.
    expected = Path(__file__).absolute().parents[1] / 'web/legal_resolution.js'
    path = Path(os.environ.get('PRJ002_RESOLUTION_UI_SOURCE', str(expected))).absolute()
    assert path == expected and path.is_relative_to(_BASE), str(path)
    return _ordinary(path)


def node_executable():
    path = Path(os.environ.get('PRJ002_TEST_NODE_EXECUTABLE', _NODE)).absolute()
    return _pinned(path, _NODE_SHA256)


def runner_source(name):
    assert name in _RUNNERS, str(name)
    size, digest = _RUNNERS[name]
    path = Path(__file__).absolute().with_name(name)
    assert path.is_relative_to(_BASE), str(path)
    return _pinned(path, digest, size=size)
