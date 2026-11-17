"""Actual forecast renderer plus existing actual workflow formatter, in three real Node zones."""
import json
import os
from pathlib import Path
import subprocess
import pytest
from tests.test_finance_forecast_ui import SCRIPT,report,NODE,JS

WORKFLOW=Path(__file__).resolve().parents[1]/'web/workflows.js'
CASES=[('2026-10-11T23:31:00+00:00','2026-10-12'),('2026-10-12T07:31:00+08:00','2026-10-12'),
    ('2026-10-11T23:31:00-07:00','2026-10-12'),('2026-10-12T00:30:00+14:00','2026-10-11'),
    ('2026-10-11','2026-10-11'),('2024-02-29T20:00:00Z','2024-03-01'),
    ('2025-02-29T20:00:00Z','时间待核对'),('2026-02-30T01:00:00Z','时间待核对'),
    ('2026-10-11T23:31:00','时间待核对'),('2026-10-11T24:00:00Z','时间待核对'),
    ('2026-10-11T23:31:00+25:00','时间待核对'),('<img src=x onerror=bad()>','时间待核对'),
    (None,'时间待核对'),(1234,'时间待核对'),('','时间待核对')]

@pytest.mark.parametrize('zone',['UTC','Asia/Shanghai','America/Los_Angeles'])
@pytest.mark.parametrize('at,expected',CASES)
def test_all_opening_history_uses_same_actual_company_formatter_without_changing_inputs(zone,at,expected):
    assert NODE
    data=report();data['opening']['opening']['data']['history']=[{'at':at,'actor':'SYN-DATE',
        'note':'SYN-HISTORY-DATE','facts':{'balance':'1000.00'}}]
    code=SCRIPT.replace('vm.createContext(context);vm.runInContext(',
        "const original=JSON.stringify(input.report);context.document.querySelector=()=>null;context.document.querySelectorAll=()=>[];vm.createContext(context);"+
        "vm.runInContext(fs.readFileSync(process.argv[2],'utf8')+'\\nglobalThis.TEST_WORKFLOW_API=WorkflowUI;',context);"+
        "context.WorkflowUI=context.TEST_WORKFLOW_API;vm.runInContext(",1)
    code=code.replace('JSON.stringify({html:',
        'JSON.stringify({rawUnchanged:JSON.stringify(input.report)===original,actualHostZone:Intl.DateTimeFormat().resolvedOptions().timeZone,html:',1)
    env=dict(os.environ);env['TZ']=zone
    result=subprocess.run([NODE,'-e',code,str(JS),str(WORKFLOW)],input=json.dumps({'report':data},ensure_ascii=False),
        capture_output=True,text=True,encoding='utf-8',env=env,timeout=20)
    assert result.returncode==0,result.stderr
    parsed=json.loads(result.stdout);html=parsed['html'][0]
    assert parsed['actualHostZone']==zone and parsed['rawUnchanged']
    assert expected+' · SYN-DATE' in html and 'SYN-HISTORY-DATE' in html
    assert '<img' not in html and 'Invalid Date' not in html
    assert len(parsed['calls'])==1 and 'payload' not in parsed['calls'][0] and not parsed['fetched']
    if isinstance(at,str) and len(at)>=10 and at[:10]!=expected:assert at[:10]+' · SYN-DATE' not in html

@pytest.mark.parametrize('months',list(range(1,13)))
def test_every_owner_requested_month_count_is_selectable_not_rounded_to_common_presets(months):
    from tests.test_finance_forecast_ui import run
    result=run({'report':report(),'months':months})
    assert len(result['calls'])==2 and result['calls'][1]['path'].endswith('months='+str(months))
    assert f'<option value="{months}"' in result['html'][0]
