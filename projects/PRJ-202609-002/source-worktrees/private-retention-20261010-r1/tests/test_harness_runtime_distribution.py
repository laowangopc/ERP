"""The actual Python launcher must ship its complete first-party ES module closure."""
import os
from pathlib import Path
import re
import shutil
import subprocess

import pytest
from agents import harness_process


MODULES = ('worker.mjs', 'session.mjs', 'local-model.mjs', 'scoped-tools.mjs', 'http-abort.mjs')
ROOT = Path(harness_process.__file__).absolute().parent / 'harness_runtime'


@pytest.mark.parametrize('name', MODULES)
def test_real_harness_launcher_dependency_is_in_distribution(name):
    path = ROOT / name
    assert path.is_file(), f'Actual Harness launch dependency missing: {path}'
    assert not path.is_symlink() and not path.is_junction()
    assert path.stat().st_nlink == 1
    assert path.read_text(encoding='utf-8').strip()


@pytest.mark.parametrize('name', MODULES)
def test_shipped_harness_dependency_has_valid_node_syntax(name):
    node = os.environ.get('PRJ002_TEST_NODE_EXECUTABLE') or shutil.which('node')
    assert node and Path(node).is_file(), 'An existing Node executable is required; no installer or skip.'
    result = subprocess.run([node, '--check', str(ROOT / name)], capture_output=True,
                            text=True, encoding='utf-8', timeout=15)
    assert result.returncode == 0, result.stderr


def test_harness_worker_local_import_closure_is_complete():
    pending, seen = ['worker.mjs'], set()
    while pending:
        name = pending.pop()
        if name in seen:
            continue
        assert name in MODULES, f'Undeclared runtime dependency: {name}'
        path = ROOT / name
        assert path.is_file(), f'Harness import closure missing: {path}'
        source = path.read_text(encoding='utf-8')
        seen.add(name)
        for relative in re.findall(r"(?:from\s*|import\s*)['\"]\./([^'\"]+)['\"]", source):
            assert '/' not in relative and '\\' not in relative
            pending.append(relative)
    assert seen == set(MODULES)
