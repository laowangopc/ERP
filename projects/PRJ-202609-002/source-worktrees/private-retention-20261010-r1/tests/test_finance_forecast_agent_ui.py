"""Actual read-only answer renderer and owner navigation; no backend/browser acceptance claim."""
import json
from pathlib import Path
import shutil
import subprocess
import pytest

JS=Path(__file__).resolve().parents[1]/'web/finance_forecast_agent.js'
SCRIPT=r'''
const vm=require('vm'),fs=require('fs');const input=JSON.parse(fs.readFileSync(0,'utf8'));
const handlers={},navigations=[],notices=[];
const root={},state={page:input.page||'agents',csrf:input.logout?'':'SYN-csrf',navigationGeneration:0};
const target={dataset:{agentForecastPeriod:input.period||'2026-09',agentForecastMonths:String(input.months||3)},
  disabled:input.disabled||false,isConnected:!input.detached,closest:()=>input.otherRoot?{}:root};
const context={state,console,esc:value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])),
  document:{addEventListener:(name,fn)=>(handlers[name]||=[]).push(fn),querySelector:selector=>selector==='#agent-domain'?{value:input.domain||'finance'}:root},
  FinancePlanningUI:{openPeriod:async(period,months)=>navigations.push({period,months})},
  notice:(message,error)=>notices.push({message,error})};
vm.createContext(context);vm.runInContext(fs.readFileSync(process.argv[1],'utf8')+'\nglobalThis.component=FinanceForecastAgentUI;',context);
(async()=>{
 const html=context.component.render(input.result);
 if(input.click)for(const fn of handlers.click||[])await fn({target:{closest:()=>target}});
 process.stdout.write(JSON.stringify({html,navigations,notices,state}));
})().catch(error=>{console.error(error.stack);process.exitCode=1;});
'''

def data():
    return {'agent':'finance','tool_call':{'name':'finance.funds_forecast'},'funds_forecast':{
        'tool':'finance.funds_forecast','available':True,'start_period':'2026-09','months':3,
        'as_of':'2026-09-14','opening_state':'current','initial_balance':'1000.00','items':[
            {'period':'2026-09','ending_balance':'-500.00','funding_gap':'500.00','unapproved_plan':False,'cash_evidence_needs_review':0},
            {'period':'2026-10','ending_balance':'-600.00','funding_gap':'600.00','unapproved_plan':False,'cash_evidence_needs_review':0},
            {'period':'2026-11','ending_balance':None,'funding_gap':None,'unapproved_plan':True,'cash_evidence_needs_review':0}]}}

def run(**payload):
    node=shutil.which('node');assert node
    payload.setdefault('result',data())
    result=subprocess.run([node,'-e',SCRIPT,str(JS)],input=json.dumps(payload,ensure_ascii=False),
        capture_output=True,text=True,encoding='utf-8',timeout=20)
    assert result.returncode==0,result.stderr
    return json.loads(result.stdout)

def test_known_gap_unknown_month_and_source_navigation_are_explicit():
    result=run();html=result['html']
    assert '滚动资金计划' in html and '资金缺口 500.00 元' in html and '资金缺口 600.00 元' in html
    assert '预计月末 待补齐' in html and '尚未批准' in html
    assert '查看完整资金计划与原件' in html and not result['navigations']

def test_zero_is_not_unknown_and_private_or_script_fields_are_not_rendered():
    row=data();tool=row['funds_forecast'];tool['initial_balance']='0.00'
    tool['items'][0]['ending_balance']='0.00';tool['items'][0]['funding_gap']='0.00'
    tool['as_of']='<img src=x onerror=bad()>'
    tool['items'][0]['private_note']='SYN-PRIVATE-NOTE';tool['originals']=['SYN-PRIVATE-ID']
    html=run(result=row)['html']
    assert '月初资金 0.00 元' in html and '预计月末 0.00 元' in html
    assert '<img' not in html and '&lt;img' in html and 'SYN-PRIVATE-' not in html

@pytest.mark.parametrize('mode',['unavailable','missing','changed-cash','invalid-range','incomplete-array','other-agent'])
def test_missing_or_invalid_projection_never_shows_a_false_sufficient_result(mode):
    row=data();tool=row['funds_forecast']
    if mode=='unavailable':tool['available']=False
    if mode=='missing':tool['opening_state']='missing';tool['initial_balance']=None
    if mode=='changed-cash':tool['items'][0]['cash_evidence_needs_review']=1;tool['items'][0]['ending_balance']=None
    if mode=='invalid-range':tool['start_period']='2026-13'
    if mode=='incomplete-array':tool['items']=[]
    if mode=='other-agent':row['agent']='people'
    html=run(result=row)['html']
    if mode=='other-agent':assert html==''
    elif mode in {'unavailable','incomplete-array'}:assert '暂不可完整展示' in html
    elif mode=='invalid-range':assert '月份范围需要重新核对' in html
    elif mode=='missing':assert '尚未登记月初资金' in html and '待补齐' in html
    else:assert '收付款依据需要重新核对' in html
    assert '资金足够' not in html

def test_owner_opens_exact_window_and_native_page_will_reread():
    result=run(click=True,months=2,period='2026-10')
    assert result['navigations']==[{'period':'2026-10','months':2}]
    assert result['state']['page']=='planning' and result['state']['navigationGeneration']==1

@pytest.mark.parametrize('changes',[{'page':'people'},{'domain':'people'},{'logout':True},{'detached':True},
    {'disabled':True},{'otherRoot':True},{'period':'2026-00'},{'months':13}])
def test_other_context_or_bad_window_cannot_navigate(changes):
    assert run(click=True,**changes)['navigations']==[]

def test_actual_page_and_native_horizon_api_are_wired():
    root=JS.parents[1];app=(root/'web/app.js').read_text(encoding='utf-8')
    index=(root/'web/index.html').read_text(encoding='utf-8')
    planning=(root/'web/finance_planning.js').read_text(encoding='utf-8')
    assert 'FinanceForecastAgentUI.render(result)' in app
    assert '/static/finance_forecast_agent.js' in index
    assert 'async function openPeriod(period,months=null)' in planning and 'FinanceForecastUI.setMonths(months)' in planning
