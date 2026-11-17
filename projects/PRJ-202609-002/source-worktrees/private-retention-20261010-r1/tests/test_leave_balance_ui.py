"""Execute actual JS with a bounded DOM substitute; never claim real browser QA."""
from pathlib import Path
import shutil
import subprocess
import pytest


@pytest.mark.parametrize('scenario',['available','stale','escape','list-escape','checks-entry','approve','allocation','selection','credit-review','close-race','retry-change'])
def test_leave_balance_ui_actual_module(scenario):
    node = shutil.which('node')
    assert node, 'Reuse the installed Node runtime; never skip.'
    reply = subprocess.run([node,str(Path(__file__).with_name('leave_balance_ui_runner.js')),scenario],
        capture_output=True,text=True,encoding='utf-8',timeout=20)
    assert reply.returncode==0, reply.stdout+'\n'+reply.stderr
    assert '"actual_module":true' in reply.stdout
    assert '"browser_dom_or_visual_acceptance":false' in reply.stdout


def test_allowance_entry_reminder_route_and_plain_copy():
    root = Path(__file__).resolve().parents[1]/'web'
    html = (root/'index.html').read_text(encoding='utf-8')
    requests = (root/'time_requests.js').read_text(encoding='utf-8')
    reminders = (root/'reminders.js').read_text(encoding='utf-8')
    ui = (root/'leave_balances.js').read_text(encoding='utf-8')
    assert html.count('/static/leave_balances.js')==1
    assert 'LeaveBalanceUI.list()' in requests and '请假额度' in requests
    assert 'LeaveBalanceUI.openFromReminder' in reminders
    for internal in ['sha256','source_fingerprint','source_version','version']:
        assert '${esc('+internal+')}' not in ui
    assert "notice('记录未保存，请重新打开账户核对后再试。',true)" in ui
