"""F11 test-only bounded D input/output adapter; no product or historical runner imports."""
from pathlib import Path
from tests.admin_legal_test_inputs import _runtime, _pinned

_BANK_BYTES = 21952
_BANK_SHA256 = '566f9f5e1e3bffa8f034b1ec52dbc7927ca418202fcdba54e58c3a455ba9bf41'
_RUNNER_BYTES = 6806
_RUNNER_SHA256 = '199663f37dcb950554ca4696e050f63be7d7e342aca66a9056bcaf1ba37f126e'


def run_root():
    # Existing shared helper checks D boundary, every ancestor and ordinary dirs.
    # Caller creates a fresh versioned test root and its observations subfolder.
    return _runtime('PRJ002_BANK_RUN_ROOT')


def web_source():
    # The actual same-version integration consumer, never a leaf patch override.
    root = _runtime('PRJ002_BANK_INTEGRATION_ROOT')
    return _pinned(root / 'web/bank.js', _BANK_SHA256, size=_BANK_BYTES)


def runner_source():
    # Fixed tests resource is copied with the tests, not assumed in a run folder.
    return _pinned(Path(__file__).absolute().with_name('bank_candidate_ui_runner.js'),
                   _RUNNER_SHA256, size=_RUNNER_BYTES)
