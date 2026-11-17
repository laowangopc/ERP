"""Procurement requirements queued for execution after development freeze."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from decimal import Decimal
from threading import Barrier
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from core.erp_office_policy import OfficePolicy,actor_snapshot
from core.erp_office_inventory import public_event,PUBLIC_ASSET
from core.erp_office_reports import procurement_sheets
from core.record_actor import record_actor,recorded_actor


def snapshot(name='first'):
    return {'actor':'platform:'+name,'display_name':'测试'+name,'tenant_id':'synthetic','roles':['BUSINESS_USER']}


def test_actor_context_keeps_only_public_snapshot_and_is_actor_bound():
    original={**snapshot(),'_sid':'private-session','_access_token':'private-token'}
    with record_actor(original):
        result=recorded_actor(original['actor'])
        assert result==snapshot()
        assert recorded_actor('platform:other') is None
        result['roles'].append('ADMIN')
        assert recorded_actor(original['actor'])['roles']==['BUSINESS_USER']
    assert recorded_actor(original['actor']) is None


def test_nested_actor_context_restores_original_and_exception_cleans_context():
    with record_actor(snapshot('first')):
        with pytest.raises(RuntimeError):
            with record_actor(snapshot('second')):
                assert recorded_actor('platform:second')['display_name']=='测试second'
                raise RuntimeError('synthetic failure')
        assert recorded_actor('platform:first')['display_name']=='测试first'
    assert recorded_actor('platform:first') is None


def test_actor_context_does_not_cross_concurrent_native_mutations():
    barrier=Barrier(2)
    def worker(name):
        with record_actor(snapshot(name)):
            barrier.wait(timeout=5)
            return recorded_actor('platform:'+name),recorded_actor('platform:'+('b' if name=='a' else 'a'))
    with ThreadPoolExecutor(max_workers=2) as pool:
        first=pool.submit(worker,'a');second=pool.submit(worker,'b')
        a,b=first.result(timeout=10),second.result(timeout=10)
    assert a[0]['actor']=='platform:a' and b[0]['actor']=='platform:b'
    assert a[1] is None and b[1] is None


@pytest.fixture
def accounts():
    auth=SimpleNamespace(identity_mode='platform',sessions={},provider=SimpleNamespace(tenant_id='synthetic'))
    def make(name,roles):
        value={**snapshot(name),'_sid':name,'username':'platform:'+name,'roles':roles}
        auth.sessions[name]=value
        return value
    buyer=make('buyer',['BUSINESS_USER']);reviewer=make('reviewer',['REVIEWER']);admin=make('admin',['ADMIN'])
    row={'kind':'purchase','data':{'office_schema':1,'office_owner':actor_snapshot(buyer),
         'procurement':{'office_submission':{'actor':buyer['username']}}}}
    return OfficePolicy(auth),buyer,reviewer,admin,row


def test_shared_stock_catalog_is_administered_separately_from_buying(accounts):
    policy,buyer,reviewer,admin,_=accounts
    policy.catalog(admin)
    for person in (buyer,reviewer):
        with pytest.raises(HTTPException):policy.catalog(person)
    guard=policy.guarded_catalog(admin,admin['username'],lambda:None)
    admin['roles']=['BUSINESS_USER']
    with pytest.raises(HTTPException):guard()


def test_receipt_correction_waiver_and_order_change_require_other_reviewer(accounts):
    policy,buyer,reviewer,_,row=accounts
    buyer['roles']=['BUSINESS_USER','REVIEWER','ADMIN']
    for action in ('correct-receipt','waive','approve-order-change'):
        policy.authority('purchase',row,action,reviewer)
        with pytest.raises(HTTPException):policy.authority('purchase',row,action,buyer)


def test_resource_event_projection_omits_employee_custody_and_other_private_fields():
    event={'action':'supplier_return','actor':'platform:buyer','occurred_on':'2026-09-02','note':'本采购退货',
           'employee_id':'private-employee','recipient':'private-person','before':{'employee_id':'private'},
           'actor_identity':snapshot('buyer'),'lot_id':'own-lot'}
    result=public_event(event)
    assert result['lot_id']=='own-lot'
    assert 'private' not in str(result)
    assert 'employee_id' not in PUBLIC_ASSET


def test_procurement_export_keeps_old_receipt_price_and_new_future_price_separate():
    proposal={'actor':'buyer','actor_identity':snapshot('buyer')}
    approval={'actor':'reviewer','actor_identity':snapshot('reviewer'),'reference':'测试审批依据'}
    p={'lines':[{'line_id':'service','description':'测试服务'}], 'order':{'prices':{'service':'10.00'}},
       'receipts':[{'id':'old','reference':'旧验收','occurred_on':'2026-09-01','actor':'buyer','lines':[
           {'line_id':'service','accepted':'2','rejected':'0','accepted_value':'20.00'}]},
           {'id':'new','reference':'新验收','occurred_on':'2026-09-03','actor':'buyer','lines':[
           {'line_id':'service','accepted':'3','rejected':'0','accepted_value':'36.00','unit_price':'12.00','order_change_id':'change'}]}],
       'order_changes':[{'reference':'变更1','status':'recorded','anticipated_net_value':'56.00',
          'proposed_terms':{'due':'2026-09-04','lines':{'service':{'ordered_quantity':'5','future_unit_price':'12.00'}}},
          'proposal':proposal,'approval':approval,'result':{'reference':'供应商确认'}}]}
    original=deepcopy(p)
    sheets=dict(procurement_sheets({'purchase':{'data':{'procurement':p}},'asset_observations':[]}))
    receipt_rows=sheets['逐批验收与原单价']
    assert receipt_rows[1][5:7]==[Decimal('20.00'),Decimal('10.00')]
    assert receipt_rows[2][5:7]==[Decimal('36.00'),Decimal('12.00')]
    assert sheets['订单变更及计入依据'][1][4]==Decimal('12.00')
    assert p==original


def test_unrecorded_order_change_is_excluded_from_actual_amount_basis():
    change={'reference':'变更待办','status':'approved','anticipated_net_value':'120.00',
        'proposed_terms':{'due':'2026-09-05','lines':{'item':{'ordered_quantity':'10','future_unit_price':'12.00'}}},
        'proposal':{'actor':'buyer'},'approval':{'actor':'reviewer','reference':'批准依据'}}
    rows=dict(procurement_sheets({'purchase':{'data':{'procurement':{'lines':[], 'order_changes':[change]}}}}))['订单变更及计入依据']
    assert rows[1][-1]=='尚未生效，不计入已发生金额'


def test_stock_directory_changes_cannot_skip_request_bound_guard(accounts):
    policy,_,_,admin,_=accounts
    with pytest.raises(HTTPException):policy.guarded_catalog(admin,admin['username'],None)


@pytest.mark.parametrize('status', ['proposed', 'approved', 'recorded'])
def test_order_change_ui_exposes_terms_and_batch_basis_without_mutating_facts(status):
    """Reviewers must see quantities/prices before approving, including safe text."""
    import json
    import os
    from pathlib import Path
    import shutil
    import subprocess
    node=os.environ.get('PRJ002_TEST_NODE_EXECUTABLE') or shutil.which('node')
    assert node, 'Pinned test Node runtime is required'
    js=r'''
const fs=require('node:fs'),vm=require('node:vm');
const {file,status}=JSON.parse(fs.readFileSync(0,'utf8'));
const esc=value=>String(value??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
const cell=value=>'<td>'+esc(value)+'</td>';
const controls={cell,table:(heads,rows)=>'<table><thead>'+heads.map(h=>'<th>'+esc(h)+'</th>').join('')+'</thead><tbody>'+rows.join('')+'</tbody></table>',
 input:label=>esc(label),textarea:label=>esc(label),baseFields:source=>source.originals.map(file=>esc(file.filename)).join(' ')};
let opened='';const sandbox={window:{},OfficeUI:{controls},esc,document:{addEventListener(){}},state:{csrf:'fake',navigationGeneration:1,dialogGeneration:1,page:'office'},
 $:()=>({open:true}),openDialog:(_title,html)=>{opened=html;},api:()=>{throw Error('Read-only rendering must not call a service');}};
vm.runInNewContext(fs.readFileSync(file,'utf8'),sandbox,{filename:file});
const before={due:'2026-11-03',lines:{service:{ordered_quantity:'2',future_unit_price:'20.00'}}};
const change={id:'change',status,reference:'TEST-CHANGE',before_terms:before,
 proposed_terms:{due:'2026-11-05',lines:{service:{ordered_quantity:'3',future_unit_price:'30.00'}}},anticipated_net_value:'80.00',
 proposal:{actor_identity:{display_name:'测试经办<script>'},evidence_ids:['prepare']},
 approval:status==='proposed'?null:{actor_identity:{display_name:'虚构独立审批人'},reference:'TEST-APPROVE',budget_exception:'虚构追加40元',evidence_ids:['prepare']},
 result:status==='recorded'?{reference:'TEST-RESULT',evidence_ids:['result']}:null};
const detail={summary:{id:'purchase'},purchase:{data:{procurement:{lines:[{line_id:'service',description:'虚构服务',unit:'次'}],
 order:{prices:{service:'20.00'}},order_changes:[change],receipts:[{reference:'TEST-OLD',occurred_on:'2026-11-02',lines:[{line_id:'service',accepted:'1',accepted_value:'20.00'}]},
 {reference:'TEST-NEW',occurred_on:'2026-11-02',lines:[{line_id:'service',accepted:'2',accepted_value:'60.00',unit_price:'30.00',order_change_id:'change'}]}]}}},
 current_order:status==='recorded'?change.proposed_terms:before,totals:{lines:{service:{net:'3',remaining:'0'}}},
 originals:[{id:'prepare',filename:'TEST-PREPARE.txt',sha256:'a'},{id:'result',filename:'TEST-RESULT.txt',sha256:'b'}]};
const original=JSON.stringify(detail),ui=sandbox.window.OfficeProcurementUI,html=ui.detailsHTML(detail);
(async()=>{if(status!=='recorded')await ui.openAction(detail,status==='proposed'?'approve-order-change':'record-order-change');
 process.stdout.write(JSON.stringify({html,opened,unchanged:original===JSON.stringify(detail)}));})().catch(e=>{console.error(e);process.exitCode=1;});
'''
    file=Path(__file__).resolve().parents[1]/'web/office_procurement.js'
    result=subprocess.run([node,'-e',js],input=json.dumps({'file':str(file),'status':status}),
                          text=True,encoding='utf-8',capture_output=True,check=True,timeout=30)
    rendered=json.loads(result.stdout)
    assert rendered['unchanged']
    html=rendered['html']
    assert all(value in html for value in ('当前订单与交付','订单变更及计入依据','逐批验收与原单价','TEST-OLD','TEST-NEW','20.00','30.00','60.00'))
    assert '测试经办&lt;script&gt;' in html and '<script>' not in html
    assert ('仅影响后续验收，旧批次金额保留' if status=='recorded' else '尚未生效，不计入已发生金额') in html
    if status!='recorded':
        assert all(value in rendered['opened'] for value in ('本次待办变更','变更前总量','拟调整总量','20.00','30.00','2026-11-05'))
    if status=='approved':
        assert 'TEST-PREPARE.txt' not in rendered['opened'] and 'TEST-RESULT.txt' in rendered['opened']
