"""Authenticated native settlement read models and real JS module behaviors."""
from pathlib import Path
import shutil
import subprocess
import pytest
from tests.conftest import setup, client
from tests.test_flows import key, post
from tests.test_offboarding_expenses import departure, unchanged
from tests.test_offboarding_settlement import BASE, check, reviewed, paid_obligation, wages, finish
from tests import test_obligations as ob


def test_detail_exposes_owned_original_metadata_and_named_sources_without_writes(client, setup):
    person=departure(client)
    wages(client,person)
    salary,_=paid_obligation(client,person,'salary')
    reviewed(client,person,{'salary':'200'})
    before=unchanged(setup[1])
    state=check(client,person)
    detail=client.get(BASE+'/'+state['plan_id'])
    assert detail.status_code==200,detail.text
    data=detail.json()
    assert len(data['originals'])==3
    assert all(item['owner_id']==state['plan_id'] and item['filename'] for item in data['originals'])
    assert data['financial'][0]['code']==salary['data']['facts']['code']
    assert data['financial'][0]['title']==salary['data']['facts']['title']
    assert data['payroll'][0]['code'] and data['payroll'][0]['amount']=='200.00'
    assert data['ready'] and unchanged(setup[1])==before


def test_reminders_include_missing_and_changed_settlement_not_false_finish(client, setup):
    person=departure(client)
    before=unchanged(setup[1])
    checks=client.get('/api/people/checks').json()
    message=next(item['message'] for item in checks if item['id']==person['id'])
    assert '工资、补偿或借款仍待核对' in message
    assert '可确认办理结果' not in message
    assert unchanged(setup[1])==before
    reviewed(client,person)
    message=next(item['message'] for item in client.get('/api/people/checks').json() if item['id']==person['id'])
    assert '工资、补偿或借款仍待核对' not in message
    ob.active(client,employee_id=person['id'],employee_category='compensation',party=person['data']['name'])
    message=next(item['message'] for item in client.get('/api/people/checks').json() if item['id']==person['id'])
    assert '工资、补偿或借款仍待核对' in message


def test_cleared_financial_sources_do_not_allow_wrong_form_amounts(client, setup):
    person=departure(client)
    paid_obligation(client,person)
    reviewed(client,person,{'compensation':'199.99'},409)
    assert not check(client,person)['ready']
    reviewed(client,person,{'compensation':'200.00'})
    assert check(client,person)['ready']


def test_departed_settlement_is_read_only_and_own_original_download_still_matches(client, setup):
    person=departure(client); reviewed(client,person)
    state=check(client,person)
    final=finish(client,person)
    before=unchanged(setup[1])
    detail=client.get(BASE+'/'+state['plan_id'])
    assert detail.status_code==200
    data=detail.json()
    assert data['employee_status']=='departed' and not data['ready']
    original=data['originals'][0]
    assert client.get(BASE+'/'+state['plan_id']+'/originals/'+original['id']).content.startswith(b'Synthetic explicit ')
    assert client.post(BASE+'/'+state['plan_id']+'/review',json={
        'key':key(),'version':data['record']['version'],'confirmed':True,'note':'测试不得改写离职历史',
        'source_fingerprint':data['source_fingerprint'],
        'items':[{key:item[key] for key in ('category','amount','original_id','reference','explanation')}
                 for item in data['record']['data']['items']]}).status_code==409
    assert unchanged(setup[1])==before
    assert final['data']['offboarding_settlement_review']['assessment']['ready']


@pytest.mark.parametrize('scenario',['empty-and-error','stale-and-readonly'])
def test_actual_settlement_ui_module(scenario):
    node=shutil.which('node')
    assert node,'Existing Node runtime required; do not skip JS gate'
    result=subprocess.run([node,str(Path(__file__).with_name('offboarding_settlement_ui_runner.js')),scenario],
                          capture_output=True,text=True,encoding='utf-8',timeout=30)
    assert result.returncode==0,result.stdout+'\n'+result.stderr
    assert '"actual_module":true' in result.stdout
