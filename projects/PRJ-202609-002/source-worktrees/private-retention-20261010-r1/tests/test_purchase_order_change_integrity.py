"""Independent recomputation, retained paid facts and isolated offline checking."""
from copy import deepcopy
from datetime import date
from io import BytesIO
import json
import subprocess
import sys
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient
from app import create_app
from core.purchase_archive_verify import verify, source
from core.purchase_order_terms import terms_digest
from tests.conftest import PASSWORD
from tests.test_purchase_order_changes import candidate, record, propose, pending
from tests.test_purchase_order_change_links import preview
from tests.test_purchases import ordered, receive, operation
from tests.test_purchase_amendments import refresh
from tests.test_cashbook import confirmed, allocate, settle, CASH
from tests.test_obligations import active, detail, act, settle as obligation_settle
from tests.test_purchase_linked_workflow import completed, case, observe, reload, STEPS
from tests.test_purchase_workflow_archive import archive, changed_bundle, edit_json


def test_explicit_payable_amend_keeps_old_basis_and_partial_settlement(candidate):
    c, app, _ = candidate
    p = receive(c, ordered(c))
    obligation = active(c, basis_kind='purchase', basis_id=p['id'], basis_reference='')
    cash = allocate(c, confirmed(c), p)
    allocation = c.get(CASH+'/'+cash['id']).json()['allocations'][0]
    obligation = obligation_settle(c, obligation, cash, '120', purchase_allocation_id=allocation['id'])
    before_cash = deepcopy(c.get(CASH+'/'+cash['id']).json())
    old_basis = deepcopy(obligation['data']['basis'])
    p = record(c, p)
    assert detail(c, obligation)['basis'].get('error')
    updated = deepcopy(obligation['data']['facts'])
    updated['amount'] = '340.00'
    updated['terms'][1].update(amount='220.00', due='2026-09-25')
    obligation = act(c, obligation, 'amend', facts=updated,
                     source_fingerprint=preview(c, p, '340.00')['fingerprint'])
    check = detail(c, obligation)
    assert not check['problems'] and check['net']=='120.00' and check['remaining']=='220.00'
    assert obligation['data']['history'][-1]['before']['basis']==old_basis
    assert c.get(CASH+'/'+cash['id']).json()==before_cash
    assert len(check['settlements'])==1


def test_withdrawal_restores_original_order_observation_without_erasing_history(candidate):
    c, _, _ = candidate
    p = ordered(c)
    row = case(c, p)
    for step in STEPS[:4]:row = observe(c, row, step)
    p = propose(c, p)
    assert reload(c, row)['business_check']['stale_steps']
    p = pending(c, p)
    assert reload(c, row)['business_check']['stale_steps']==[]
    assert p['data']['procurement']['order_changes'][0]['withdrawal']


def test_oversize_change_ledger_rolls_back_entire_command(candidate, monkeypatch):
    c, app, _ = candidate
    p = ordered(c)
    before = app.state.domains['people_admin'].admin.export()
    monkeypatch.setattr('core.purchase_order_terms.MAX_CHANGE_BYTES', 16)
    propose(c, p, status=409)
    assert app.state.domains['people_admin'].admin.export()==before


@pytest.fixture(scope='module')
def mixed_archive(tmp_path_factory):
    root = tmp_path_factory.mktemp('order-change-offline')
    (root/'SYNTHETIC_ONLY').write_text('function-agents-integration/1\n', encoding='utf-8')
    app = create_app(root, password=PASSWORD, today=lambda:date(2026,9,14))
    with TestClient(app, base_url='http://127.0.0.1') as c:
        c.headers['x-csrf-token']=c.post('/api/login',json={'username':'admin','password':PASSWORD}).json()['csrf']
        p = receive(c, ordered(c))
        p = operation(c, receive(c, record(c,p), '2'), 'finish')
        allocate(c, confirmed(c,amount='340'), p, '340')
        settle(c,p,invoice_exception='虚构无票核准依据',contract_exception='虚构无需合同核准依据')
        p = operation(c,refresh(c,p),'archive')
        _,row = completed(c,p)
        raw = archive(c,row).content
    with ZipFile(BytesIO(raw)) as packed:
        return {name:packed.read(name) for name in packed.namelist()}


def test_new_standalone_checker_has_no_framework_or_package_execution(mixed_archive,tmp_path):
    script = tmp_path/'trusted-checker.py'
    script.write_bytes(source())
    package = changed_bundle(mixed_archive,tmp_path,lambda files,manifest:None)
    before = set(tmp_path.iterdir())
    result = subprocess.run([sys.executable,'-B','-I',str(script),str(package)],cwd=tmp_path,
        capture_output=True,text=True,encoding='utf-8',timeout=20)
    assert result.returncode==0,result.stderr
    assert json.loads(result.stdout)['result']=='PASS' and set(tmp_path.iterdir())==before
    with ZipFile(package) as packed:
        assert packed.read('Verify-Purchase.py')==script.read_bytes()


@pytest.mark.parametrize('fault',['no-result','no-approval','forged-forecast','old-batch-repriced',
    'new-batch-old-price','lost-ledger','recorded-withdrawn','asset-intake-price','reused-result',
    'historical-prefix','unrelated-private-file'])
def test_rehashing_cannot_hide_order_change_or_price_relationship_fault(mixed_archive,tmp_path,fault):
    def corrupt(files,manifest):
        prefix='admin/purchase/'+manifest['business']['id']
        path=prefix+'/record.json'
        if fault=='asset-intake-price':
            names=[name for name in files if name.startswith(prefix+'/intake/assets/')]
            name=next(name for name in names if json.loads(files[name])['sources'][0].get('order_change_id'))
            edit_json(files,name,lambda value:value['history'][0].update(intake_amount='999.00'))
            return
        if fault=='unrelated-private-file':
            files['unrelated/employees-private.csv']=b'fictional unrelated private data'
            return
        def native(row):
            p=row['data']['procurement'];change=p['order_changes'][0]
            if fault=='no-result':change['result']=None
            elif fault=='no-approval':change['approval']=None
            elif fault=='forged-forecast':
                change['anticipated_net_value']='999.00'
                from core.purchase_order_terms import change_fingerprint
                change['approval']['proposal_fingerprint']=change_fingerprint(change)
                change['result']['approved_fingerprint']=terms_digest(change['approval'])
            elif fault=='old-batch-repriced':p['receipts'][0]['lines'][0].update(unit_price='120.00',accepted_value='120.00')
            elif fault=='new-batch-old-price':p['receipts'][1]['lines'][0].update(order_change_id=None,unit_price='100.00',accepted_value='200.00')
            elif fault=='lost-ledger':p['order_changes']=[]
            elif fault=='recorded-withdrawn':change['status']='withdrawn'
            elif fault=='reused-result':change['result']['evidence_ids']=change['proposal']['evidence_ids']
            else:change['before_progress']['receipts'][0]['lines'][0]['accepted']='0'
        edit_json(files,path,native)
    with pytest.raises(ValueError):verify(changed_bundle(mixed_archive,tmp_path,corrupt))
