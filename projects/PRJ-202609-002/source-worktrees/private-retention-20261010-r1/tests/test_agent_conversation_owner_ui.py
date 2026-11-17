"""Execute the actual entire app and API with synthetic delayed responses, not a browser claim."""
import json
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
RUNNER = Path(__file__).with_name('agent_conversation_owner_runner.js')
SCENARIOS = [
    'normal-existing', 'normal-new',
    'pre-detached', 'pre-page', 'pre-session', 'pre-domain', 'pre-case', 'pre-conversation',
    'new-case', 'new-domain', 'new-page', 'new-navigation-aba', 'new-session', 'new-form',
    'new-target', 'new-question', 'new-focus', 'new-input-aba',
    'turn-case', 'turn-domain', 'turn-page', 'turn-navigation-aba', 'turn-session',
    'turn-form', 'turn-target', 'turn-question', 'turn-focus', 'turn-input-aba',
    'turn-conversation', 'turn-choice', 'turn-late-401', 'turn-late-body', 'turn-late-error',
    'read-case', 'read-session', 'read-form', 'read-target', 'read-navigation-aba',
    'duplicate-new', 'duplicate-turn', 'wrong-start-owner', 'wrong-turn-owner',
]


@pytest.mark.parametrize('domain', ['finance', 'legal', 'people', 'admin'])
@pytest.mark.parametrize('scenario', SCENARIOS)
def test_actual_conversation_page_keeps_question_and_reply_with_the_owner(domain, scenario):
    node = shutil.which('node')
    assert node, 'Existing Node.js is required for the actual app regression.'
    result = subprocess.run([node, str(RUNNER), scenario, str(ROOT / 'web/app.js'), domain],
        capture_output=True, text=True, encoding='utf-8', timeout=15)
    assert result.returncode == 0, result.stderr
    observed = json.loads(result.stdout)
    assert observed['state'] == 'PASS'
    assert observed['actual_entire_app_and_api'] is True
    assert observed['domain'] == domain
    assert observed['real_network_calls'] == 0
    assert observed['browser_or_visual_acceptance'] is False
