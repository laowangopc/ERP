"""Adjacent actual inventory/reminder consumers and existing native form contracts."""
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess

import pytest

NODE = Path(os.environ.get('PRJ002_TEST_NODE_EXECUTABLE','C:/Users/Xiaoniba/AppData/Local/nvm/v26.11.1/node.exe'))
NODE_SHA = 'a619e2e09eb0d50ef4c733d678b4d22689d2afef138cd67fd3fa107b535f8819'
ROOT = Path(__file__).resolve().parents[1]
SCENARIOS = ['native-read:' + action + ':' + mode for action in ['inventories', 'inventory', 'count']
             for mode in ['stable', 'page-success', 'other-error', 'csrf-auth']] + [
    'reminder:asset', 'reminder:inventory', 'reminder:late-page', 'reminder:late-auth',
    'direct-close', 'transfer-payload', 'resolve-lost-payload', 'upload-payload', 'upload-late-other',
    'inventory-new-payload', 'inventory-count-payload', 'inventory-finish-payload']


@pytest.mark.parametrize('scenario', SCENARIOS)
def test_actual_adjacent_asset_inventory_reminder_and_native_payload(scenario, tmp_path):
    assert NODE.is_file() and not NODE.is_symlink()
    assert sha256(NODE.read_bytes()).hexdigest() == NODE_SHA
    asset = ROOT / 'web/assets.js'
    app = ROOT / 'web/app.js'
    result = subprocess.run([str(NODE), str(Path(__file__).with_name('asset_ui_lifecycle_runner.js')),
                             str(asset), str(app), scenario], capture_output=True,
                            text=True, encoding='utf-8', timeout=20)
    observation = {'scenario': scenario, 'actual_exit': result.returncode, 'stdout': result.stdout,
                   'stderr': result.stderr, 'asset_source': str(asset),
                   'asset_sha256': sha256(asset.read_bytes()).hexdigest(),
                   'app_source': str(app), 'app_sha256': sha256(app.read_bytes()).hexdigest(),
                   'binary': str(NODE), 'binary_sha256': NODE_SHA, 'not_a_browser': True}
    (tmp_path / 'NODE-OBSERVATION.json').write_text(json.dumps(observation, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    assert result.returncode == 0, result.stdout + '\n' + result.stderr
    record = json.loads(result.stdout)
    assert record['scenario'] == scenario and record['result'] == 'PASS'
    assert record['actual_entire_asset_ui'] and record['actual_app_api_and_openDialog']
    assert record['not_a_browser'] and record['real_network_calls'] == 0
    assert record['origins']['asset']['sha256'] == observation['asset_sha256']
    assert record['origins']['app']['sha256'] == observation['app_sha256']
