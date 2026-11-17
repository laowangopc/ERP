"""Entire actual UI + pinned app consumers; synthetic Node DOM, not a browser."""
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess

import pytest

NODE = Path(os.environ.get('PRJ002_TEST_NODE_EXECUTABLE','C:/Users/Xiaoniba/AppData/Local/nvm/v26.11.1/node.exe'))
NODE_SHA = 'a619e2e09eb0d50ef4c733d678b4d22689d2afef138cd67fd3fa107b535f8819'
ROOT = Path(__file__).resolve().parents[1]
SCENARIOS = ['stable'] + ['switch:' + outcome for outcome in ['ok', 'error', 'auth', 'json']] + [
    'late:' + kind + ':' + outcome for kind in ['page', 'same-page', 'close', 'other-dialog', 'csrf', 'hidden']
    for outcome in ['ok', 'error', 'auth']
] + ['form-read:' + action + ':' + outcome for action in ['settle', 'edit', 'new'] for outcome in ['ok', 'error', 'auth']] + [
    'presubmit:' + mode for mode in ['detached', 'closed', 'foreign', 'basis', 'double', 'retry', 'retry-edited']
] + ['candidate-basis'] + ['search:' + kind + ':' + outcome for kind in ['candidate', 'receipt'] for outcome in ['ok', 'error', 'auth']] + [
    'search-order', 'write-late:ok', 'write-late:error', 'write-late:auth', 'upload-presend-close', 'receipt-late', 'reminder-late'
]
SCENARIOS += ['current-error'] + ['action:' + name for name in ['submit', 'approve', 'return', 'cancel', 'release', 'close', 'reopen']] + [
    'edit-payload', 'new-payload', 'candidate-search-stable', 'upload-payload', 'upload-retry', 'write-json-late', 'known-rejection-edit', 'list-late'
]
SCENARIOS += ['switch:network'] + ['candidate-invalid:' + mode for mode in ['missing','blank','negative','overflow','malformed']] + ['settle-unknown-retry','new-double','new-retry']
SCENARIOS += ['source-edit-retain','source-edit-clear','source-new'] + ['duplicate:' + mode for mode in ['blank','incomplete','detached','closed','basis','late','retry','legacy']] + ['duplicate-structured-approved','duplicate-history']
SCENARIOS += ['duplicate:unconfirmed','duplicate:waive','duplicate:index']
SCENARIOS += ['duplicate-proof:' + kind for kind in ['missing', 'empty', 'shared', 'wrong-type', 'bad-digest']]


@pytest.mark.parametrize('scenario', SCENARIOS)
def test_actual_reimbursement_ui_binds_reads_forms_candidates_and_retry(scenario, tmp_path):
    assert NODE.is_file() and not NODE.is_symlink()
    assert sha256(NODE.read_bytes()).hexdigest() == NODE_SHA
    ui = Path(os.environ.get('REIMBURSEMENT_UI_SOURCE', str(ROOT / 'web/reimbursements.js')))
    app = Path(os.environ.get('REIMBURSEMENT_UI_APP_SOURCE', str(ROOT / 'web/app.js')))
    result = subprocess.run([str(NODE), str(Path(__file__).with_name('reimbursement_ui_lifecycle_runner.js')),
                             str(ui), str(app), scenario], capture_output=True, text=True, encoding='utf-8', timeout=20)
    record = {'scenario': scenario, 'actual_exit': result.returncode, 'stdout': result.stdout, 'stderr': result.stderr,
              'ui_source': str(ui), 'ui_sha256': sha256(ui.read_bytes()).hexdigest(), 'app_source': str(app),
              'app_sha256': sha256(app.read_bytes()).hexdigest(), 'node': str(NODE), 'node_sha256': NODE_SHA}
    sink = Path(os.environ.get('REIMBURSEMENT_UI_OBSERVATIONS', str(tmp_path)))
    sink.mkdir(parents=True, exist_ok=True)
    (sink / (scenario.replace(':', '-') + '.json')).write_text(json.dumps(record, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    assert result.returncode == 0, result.stdout + '\n' + result.stderr
    observed = json.loads(result.stdout)
    assert observed['scenario'] == scenario and observed['result'] == 'PASS'
    assert observed['actual_entire_reimbursement_ui'] and observed['actual_app_api_and_openDialog']
    assert observed['not_a_browser'] and observed['real_network_calls'] == 0
    assert observed['origins']['ui']['sha256'] == record['ui_sha256']
    assert observed['origins']['app']['sha256'] == record['app_sha256']
