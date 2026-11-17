"""Real Node module behavior; no browser, screenshots or visual acceptance claim."""
from pathlib import Path
import shutil
import subprocess
import pytest


@pytest.mark.parametrize('scenario', ['locked','password','escape','lock','expiry','close-race','download-race','upload-race'])
def test_private_material_ui_context_and_password_lifetime(scenario):
    node = shutil.which('node')
    assert node, 'Reuse existing Node; do not skip or download a runtime'
    result = subprocess.run([node, str(Path(__file__).with_name('private_people_ui_runner.js')), scenario],
        capture_output=True, text=True, encoding='utf-8', timeout=20)
    assert result.returncode == 0, result.stdout + '\n' + result.stderr
    assert '"actual_module":true' in result.stdout
    assert '"browser_dom_or_visual_acceptance":false' in result.stdout


def test_private_entry_loaded_and_old_dialog_logout_clear_sensitive_view():
    root = Path(__file__).resolve().parents[1] / 'web'
    html = (root / 'index.html').read_text(encoding='utf-8')
    employment = (root / 'employment.js').read_text(encoding='utf-8')
    app = (root / 'app.js').read_text(encoding='utf-8')
    assert html.count('/static/private_people.js') == 1
    assert "b('私密资料','private')" in employment
    assert 'PrivatePeopleUI.open(s.row)' in employment
    assert "owner!=='private-people'" in app and app.count('PrivatePeopleUI.leave()') == 2
    private = (root / 'private_people.js').read_text(encoding='utf-8')
    assert 'localStorage' not in private and 'sessionStorage' not in private
