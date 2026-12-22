"""F11 test-only bounded D input/output adapter; no product or historical runner imports."""
from pathlib import Path
from tests.admin_legal_test_inputs import _runtime, _pinned

_BANK_BYTES = 17100
_BANK_SHA256 = '379db60f3bd84a29f522594a84065affbe9f1a1af6a93574a43a18bd93040da2'
_RUNNER_BYTES = 7185
_RUNNER_SHA256 = '9e0020a5cc91d5e72aca392e95a9be03c7158ed9c707aa67743979fb87a2f106'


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
