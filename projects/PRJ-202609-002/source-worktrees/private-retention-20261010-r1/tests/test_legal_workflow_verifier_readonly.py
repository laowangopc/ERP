"""The shipped trusted CLI must not create caches beside its source files."""
from pathlib import Path
import subprocess
import sys

import pytest

from tests.test_legal_document_workflows import archive, closed, prepared


@pytest.mark.parametrize('shipped_names', [False, True])
@pytest.mark.parametrize('valid_archive', [False, True])
def test_isolated_trusted_verifier_keeps_its_directory_read_only(
        client, tmp_path, shipped_names, valid_archive):
    native, _ = prepared(client)
    row = closed(client, native)
    packet = tmp_path / 'synthetic-document-sop.zip'
    packet.write_bytes(archive(client, row) if valid_archive else b'synthetic-invalid-zip')
    trusted = tmp_path / 'trusted-source'
    trusted.mkdir()
    root = Path(__file__).resolve().parents[1] / 'core'
    names = {'legal_document_workflow_verify.py': 'Verify-Contract-Workflow.py',
             'legal_document_archive_verify.py': 'Verify-Contract-Documents.py'}
    for source, shipped in names.items():
        (trusted / (shipped if shipped_names else source)).write_bytes((root/source).read_bytes())
    before = {p.relative_to(trusted).as_posix(): p.read_bytes()
              for p in trusted.rglob('*') if p.is_file()}
    checker = trusted / (names['legal_document_workflow_verify.py'] if shipped_names
                         else 'legal_document_workflow_verify.py')
    # -I deliberately ignores inherited no-bytecode environment settings.
    result = subprocess.run([sys.executable, '-I', '-S', str(checker), str(packet)],
                            capture_output=True, timeout=20)
    assert result.returncode == (0 if valid_archive else 2), result.stdout + result.stderr
    assert result.stdout.startswith(b'PASS:' if valid_archive else b'FAIL:')
    after = {p.relative_to(trusted).as_posix(): p.read_bytes()
             for p in trusted.rglob('*') if p.is_file()}
    assert after == before, 'The read-only verifier must not generate a companion cache'
    assert not any(p.is_dir() for p in trusted.rglob('*'))
