"""Actual purchase summary renderer in a synthetic VM, not browser acceptance."""
import json
import os
from pathlib import Path
import subprocess

import pytest

ROOT=Path(__file__).absolute().parents[1]
RUNNER=r'''
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const scenario=process.argv[2];
const esc=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const context={document:{addEventListener(){}},esc};vm.createContext(context);
vm.runInContext(fs.readFileSync(process.argv[1]+'/web/purchases.js','utf8')+'\nglobalThis.purchase=PurchaseUI;',context);
assert.equal(typeof context.purchase.agentSummary,'function');
const summary={registered_purchases:3,checked_purchases:3,omitted_purchases:0,pending_purchases:1,
  completed_purchases:1,cancelled_purchases:1,needs_review_purchases:0,legacy_purchases:0,outside_period_purchases:0,
  coverage_complete:true,stages:{record:0,selection:0,approval:0,order:0,delivery:0,posting:0,financial:1,archive:0},
  due:{overdue:1,today:0,upcoming:0}};
const result={agent:'admin',tool_call:{name:'admin.purchase_summary'},purchase_summary:{tool:'admin.purchase_summary',
  available:true,as_of:'2026-09-14',period:null,scope_note:'按全部已登记采购核对',summary,items:[
    {id:'12345678-1234-1234-1234-123456789abc',version:1,kind:'purchase',code:'TEST-<img src=x>',status:'pending',step:'financial',
     due:'2026-09-13',message:'测试付款待核对',next_action:'核对付款退款及合同票据'}],omitted_items:0}};
if(scenario==='other')result.agent='people';
if(scenario==='unavailable'){result.purchase_summary.available=false;result.purchase_summary.summary=null;}
if(scenario==='partial'){summary.checked_purchases=2;summary.omitted_purchases=1;summary.cancelled_purchases=0;summary.coverage_complete=false;}
if(scenario==='malformed'){summary.completed_purchases=100;}
if(scenario==='negative'){summary.pending_purchases=-1;}
const html=context.purchase.agentSummary(result);
if(scenario==='other')assert.equal(html,'');
else if(['unavailable','malformed','negative'].includes(scenario)){
  assert(html.includes('暂不能完整核对'));assert(!html.includes('已办结 100'));assert(!html.includes('undefined'));
}else{
  assert(html.includes('采购进度'));assert(html.includes('已办结 1'));assert(html.includes('待继续 1'));
  assert(html.includes('TEST-&lt;img src=x&gt;'));assert(!html.includes('<img src=x>'));
  assert(html.includes('核对付款退款及合同票据'));assert(!html.includes('：financial'));
  if(scenario==='partial')assert(html.includes('1 条本次未核对'));
}
console.log(JSON.stringify({scenario,passed:true,real_browser:false,network_calls:0}));
'''


@pytest.mark.parametrize('scenario',['valid','other','unavailable','partial','malformed','negative'])
def test_native_summary_renderer_validates_counts_and_escapes_labels(scenario):
    done=subprocess.run([os.environ['PRJ002_TEST_NODE_EXECUTABLE'],'-e',RUNNER,str(ROOT),scenario],
        capture_output=True,text=True,encoding='utf-8',timeout=20)
    assert done.returncode==0,done.stderr
    assert json.loads(done.stdout)==dict(scenario=scenario,passed=True,real_browser=False,network_calls=0)
