"""L12 test-only ordinary same-version inputs; no required observation env or product import."""
import os
from pathlib import Path
from tests.admin_legal_test_inputs import _ordinary, _pinned

_BASE = Path(os.environ.get('PRJ002_TEST_RUNTIME_BASE','D:/CodexRuntime/function-agents-integration'))
_NODE = 'C:/Users/Xiaoniba/AppData/Local/nvm/v26.11.1/node.exe'
_NODE_SHA256 = 'a619e2e09eb0d50ef4c733d678b4d22689d2afef138cd67fd3fa107b535f8819'
_RUNNERS = {
    'resolution_recheck_ui_runner.js': (4871, '3444aedd1c889f196d763eecb8e1e5da6032c7d44a8d033ec2c5de0adfd88507'),
    'resolution_lifecycle_ui_runner.js': (6271, 'a9e6cb8d8aab65b40ccd06d769d3d41cef90ea7837e06c3b7a497e4182d35de2'),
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
