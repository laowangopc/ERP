"""Actual Node execution of forecast reads, owner confirmations and stale-context rejection."""
import json
from pathlib import Path
import shutil
import subprocess
import pytest

ROOT = Path(__file__).resolve().parents[1]
JS = ROOT / 'web/finance_forecast.js'
NODE = shutil.which('node')
SCRIPT = r'''
const vm=require('vm'),fs=require('fs');
const input=JSON.parse(fs.readFileSync(0,'utf8'));
const handlers={},calls=[],notices=[],slots=[],dialogs=[],fetched=[];
let activeForm=null,pending=[];
const state={page:'planning',csrf:'owner-csrf',navigationGeneration:0,dialogGeneration:0,dialogOwner:''};
const detail={open:false,isConnected:true,close(){this.open=false;state.dialogGeneration++;}};
const formFor=(id,values={})=>({id,isConnected:true,values,_key:null});
const body={querySelector(){return activeForm;}};
const document={addEventListener(name,fn){(handlers[name]||=[]).push(fn);},createElement(){
  const el={id:'',className:'',isConnected:false,innerHTML:''};slots.push(el);return el;
}};
const first={insertAdjacentElement(_position,el){el.isConnected=true;}};
const esc=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const context={document,state,esc,realData:input.real||false,console,crypto:{randomUUID:()=> 'SYN-key-12345678'},
  confirmCheck:'<label><input name="confirmed" type="checkbox" required>已核对</label>',
  $:selector=>selector==='#detail'?detail:selector==='#dialog-body'?body:null,
  notice:(message,error)=>notices.push({message,error}),
  openDialog(title,html,owner){state.dialogGeneration++;state.dialogOwner=owner;detail.open=true;dialogs.push({title,html});activeForm=formFor(html.match(/<form id="([^"]+)"/)[1],input.values||{});},
  api:async(path,payload,_extra,current)=>{
    calls.push({path,payload});
    if(payload){if(input.postError)throw new Error('合成版本已变化');return {id:'SYN-row'};}
    if(input.defer){return new Promise(resolve=>pending.push(resolve));}
    if(input.readError)throw new Error('合成读取失败，请重试');
    return input.report;
  },
  fetch:async(path,options)=>{fetched.push({path,method:options.method,headers:options.headers});return {ok:!input.uploadError,json:async()=>input.uploadError?{detail:'合成原件未保存'}:{id:'SYN-row'}};},
  FormData:class {constructor(el){this.values=el.values;}get(name){return this.values[name]??null;}has(name){return Boolean(this.values[name]);}getAll(name){const value=this.values[name];return Array.isArray(value)?value:value?[value]:[];}},
  FinancePlanningUI:{openPeriod:async(period)=>calls.push({navigation:period})},
  CashUI:{open:async(id)=>calls.push({cash:id})}
};
vm.createContext(context);vm.runInContext(fs.readFileSync(process.argv[1],'utf8')+'\nglobalThis.component=FinanceForecastUI;',context);
const dispatch=async(name,event)=>{for(const handler of handlers[name]||[])await handler(event);};
(async()=>{
  const task=context.component.renderInto(first,input.period||'2026-09');
  if(input.defer){
    await Promise.resolve();
    if(input.changePage)state.page='legal';
    if(input.logout)state.csrf='';
    if(input.navigation)state.navigationGeneration++;
    if(input.remount){slots[0].isConnected=false;const next=context.component.renderInto(first,'2026-10');await Promise.resolve();pending[1](input.nextReport);await next;}
    pending[0](input.report);
  }
  await task;
  if(input.months)await dispatch('change',{target:{id:'forecast-months',value:String(input.months)}});
  if(input.action){
    const target={dataset:{forecast:input.action,value:input.value||''},disabled:false,isConnected:true};
    await dispatch('click',{target:{closest:()=>target}});
  }
  if(input.submit&&activeForm){
    if(input.stalePage)state.page='people';if(input.staleCsrf)state.csrf='new-csrf';
    if(input.staleDialog)state.dialogGeneration++;if(input.staleNavigation)state.navigationGeneration++;
    if(input.detached)activeForm.isConnected=false;
    const submitter={disabled:false,isConnected:true};
    await dispatch('submit',{target:activeForm,submitter,preventDefault(){}});
  }
  process.stdout.write(JSON.stringify({html:slots.map(slot=>slot.innerHTML),calls,notices,dialogs,fetched,dialogOpen:detail.open}));
})().catch(error=>{console.error(error.stack);process.exitCode=1;});
'''


def report(*, opening=True, confirmed=True, missing=False, gap=False):
    row = {'id': 'SYN-opening', 'version': 3, 'data': {'status': 'confirmed' if confirmed else 'draft',
        'facts': {'period': '2026-09', 'as_of': '2026-09-01', 'balance': '1000.00',
                  'basis_reference': '<SYN basis>', 'note': '合成全部人民币资金范围说明'}, 'history': []}}
    detail = {'opening': row if opening else None, 'current': bool(opening and confirmed),
              'problem': '' if opening and confirmed else '尚未确认月初资金，不会以零代替。',
              'originals': [{'id': 'SYN-proof', 'filename': '<SYN原件>.txt'}] if opening else []}
    item = {'period': '2026-09', 'status': 'blocked' if missing else 'projected',
        'opening_balance': '1000.00', 'ending_balance': None if missing else '-300.00' if gap else '900.00',
        'funding_gap': None if missing else '300.00' if gap else '0.00',
        'actual': {'net_inflow': '0.00', 'net_outflow': '100.00'},
        'remaining': {'net_inflow': None if missing else '0.00', 'net_outflow': None if missing else '0.00'},
        'projected': {'net_inflow': None if missing else '0.00', 'net_outflow': None if missing else '100.00'},
        'issues': [{'kind': 'approved_plan_missing', 'message': '本月计划未批准，请补齐。'}] if missing else [],
        'entries': [{'id': 'SYN-cash', 'reference': '<SYN cash>', 'amount': '100.00', 'current': True}]}
    return {'opening': detail, 'complete': not missing and detail['current'], 'rows': [item],
            'data_boundary': '这不是实时银行余额，不批准付款，也不会发送云模型。'}


def run(payload):
    assert NODE, 'Existing Node runtime required; installing a replacement is out of scope.'
    result = subprocess.run([NODE, '-e', SCRIPT, str(JS)], input=json.dumps(payload, ensure_ascii=False),
                            text=True, encoding='utf-8', capture_output=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout)


@pytest.mark.parametrize('kind', ['known', 'missing-opening', 'draft-opening', 'missing-plan', 'gap', 'past', 'source-changed', 'unknown-carry'])
def test_forecast_render_reads_once_escapes_and_distinguishes_unknown(kind):
    data = report(opening=kind!='missing-opening', confirmed=kind!='draft-opening',
                  missing=kind=='missing-plan', gap=kind=='gap')
    if kind=='past': data['rows'][0]['status']='actual_only'
    if kind=='source-changed':
        data['rows'][0]['issues']=[{'message':'收付款原件需要重新核对。','entry_id':'SYN-cash'}]
        data['rows'][0]['entries'][0]['current']=False
    if kind=='unknown-carry':data['rows'][0]['ending_balance']=None
    result = run({'report':data})
    html = result['html'][0]
    assert len(result['calls']) == 1 and 'payload' not in result['calls'][0]
    assert result['calls'][0]['path'].endswith('start_period=2026-09&months=6')
    assert '滚动资金计划' in html and '<SYN cash>' not in html and '&lt;SYN cash&gt;' in html
    assert '<SYN basis>' not in html and not result['fetched']
    if kind in {'missing-opening','draft-opening'}: assert '待核对' in html
    if kind=='missing-plan':assert '待补齐' in html and '本月计划未批准' in html
    if kind=='gap':assert '资金缺口 300.00 元' in html and '-300.00 元' in html
    if kind=='past':assert '已结束月份' in html
    if kind=='source-changed':assert '核对收付款原件' in html and '原件待核对' in html
    if kind=='unknown-carry':assert '不能接续计算' in html


@pytest.mark.parametrize('change', ['changePage','logout','navigation','remount'])
def test_late_read_cannot_overwrite_other_context(change):
    later=report();later['rows'][0]['period']='2026-10'
    result=run({'report':report(), 'defer':True, change:True, 'nextReport':later})
    assert '正在核对' in result['html'][0] and '预计月末资金' not in result['html'][0]
    if change=='remount':assert '2026-10' in result['html'][1] and '预计月末资金' in result['html'][1]


def test_read_failure_has_retry_without_business_write():
    result=run({'report':report(), 'readError':True})
    assert '合成读取失败' in result['html'][0] and '重新读取资金计划' in result['html'][0]
    assert len(result['calls'])==1 and not result['fetched']


def test_select_horizon_and_plan_navigation_are_only_reads():
    result=run({'report':report(), 'months':3, 'action':'plan', 'value':'2026-10'})
    assert result['calls'][1]['path'].endswith('months=3')
    assert result['calls'][2]=={'navigation':'2026-10'}
    assert not any('payload' in row for row in result['calls'])


def test_owner_saves_opening_not_confirmation_or_payment():
    result=run({'report':report(opening=False), 'action':'edit', 'submit':True,
        'values':{'balance':'1200.01','basis_reference':'SYN-001','note':'合成全部账户月初依据说明',
                  'coverage':True,'confirmed':True}})
    writes=[row for row in result['calls'] if 'payload' in row]
    assert len(writes)==1 and writes[0]['path'].endswith('/opening/2026-09')
    body=writes[0]['payload'];assert body['version']==0 and body['balance']=='1200.01'
    assert body['coverage']=='all_recorded_cash_accounts' and body['synthetic'] is True
    assert 'actor' not in body and not result['fetched']
    assert result['notices'][0]['message'].startswith('月初资金已保存为待核对')


def test_confirmation_requires_selected_original_and_uses_frozen_version():
    result=run({'report':report(confirmed=False), 'action':'confirm', 'submit':True,
        'values':{'evidence_ids':['SYN-proof'],'note':'合成原件与金额逐项核对完成','confirmed':True}})
    writes=[row for row in result['calls'] if 'payload' in row]
    assert len(writes)==1 and writes[0]['path'].endswith('/SYN-opening/confirm')
    assert writes[0]['payload']['version']==3 and writes[0]['payload']['evidence_ids']==['SYN-proof']
    assert '选择已核对的月初资金依据' in result['dialogs'][0]['html']


@pytest.mark.parametrize('action,values,message', [
    ('edit',{'balance':'1','note':'合成原件范围说明','confirmed':True},'账户范围'),
    ('confirm',{'note':'合成原件范围说明','confirmed':True},'至少选择一件')])
def test_missing_owner_input_never_writes(action,values,message):
    result=run({'report':report(confirmed=False), 'action':action, 'submit':True, 'values':values})
    assert not any('payload' in row for row in result['calls']) and message in result['notices'][0]['message']


@pytest.mark.parametrize('change', ['stalePage','staleCsrf','staleDialog','staleNavigation','detached'])
def test_stale_confirmation_context_never_posts(change):
    result=run({'report':report(confirmed=False), 'action':'confirm', 'submit':True, change:True,
        'values':{'evidence_ids':['SYN-proof'],'note':'合成原件范围核对说明','confirmed':True}})
    assert not any('payload' in row for row in result['calls']) and not result['fetched']


def test_original_upload_uses_csrf_owner_version_not_cloud():
    result=run({'report':report(confirmed=False), 'action':'upload', 'submit':True,
        'values':{'original':{'size':30,'name':'SYN月初依据.txt'},'reason':'合成月初依据'}})
    assert len(result['fetched'])==1 and result['fetched'][0]['path'].endswith('/SYN-opening/originals')
    headers=result['fetched'][0]['headers']
    assert headers['X-CSRF-Token']=='owner-csrf' and headers['X-Record-Version']=='3'
    assert not any('payload' in row for row in result['calls'])


def test_oversized_upload_does_not_send_file():
    result=run({'report':report(confirmed=False), 'action':'upload', 'submit':True,
        'values':{'original':{'size':8*1024*1024+1,'name':'SYN.txt'},'reason':'合成月初依据'}})
    assert not result['fetched'] and '8 MB' in result['notices'][0]['message']


def test_reopen_preserves_boundary_and_production_mode():
    result=run({'report':report(), 'action':'reopen', 'submit':True, 'real':True,
        'values':{'note':'本人需要重新核对月初资金范围','confirmed':True}})
    writes=[row for row in result['calls'] if 'payload' in row]
    assert len(writes)==1 and writes[0]['path'].endswith('/SYN-opening/reopen')
    assert writes[0]['payload']['synthetic'] is False
    assert '旧事实、原件和确认历史保留' in result['dialogs'][0]['html']


def test_conflict_keeps_dialog_and_error_no_false_confirmation():
    result=run({'report':report(confirmed=False), 'action':'confirm', 'submit':True,'postError':True,
        'values':{'evidence_ids':['SYN-proof'],'note':'合成本人核对原件完成','confirmed':True}})
    assert result['dialogOpen'] and result['notices'][0]['error']
    assert '合成版本已变化' in result['notices'][0]['message']


def test_component_is_mounted_in_existing_monthly_planning():
    page=(ROOT/'web/index.html').read_text(encoding='utf-8')
    planning=(ROOT/'web/finance_planning.js').read_text(encoding='utf-8')
    assert page.count('/static/finance_forecast.js')==1
    assert page.index('/static/finance_forecast.js')<page.index('/static/finance_planning.js')
    assert 'FinanceForecastUI.renderInto(first,period)' in planning
    assert 'renderGeneration===generation' in planning and 'state.navigationGeneration===navigation' in planning
    assert 'return {render,openPeriod};' in planning
