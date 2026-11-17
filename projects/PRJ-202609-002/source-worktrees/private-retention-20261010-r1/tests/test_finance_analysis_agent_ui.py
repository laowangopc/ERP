"""Actual agent analysis render fragment: unknown is not zero or no plan."""
import json
import os
from pathlib import Path
import subprocess

import pytest

ROOT=Path(os.environ.get('PRJ002_TEST_UI_ROOT',str(Path(__file__).absolute().parents[1])))
RUNNER=r'''
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const source=fs.readFileSync(process.argv[1]+'/web/app.js','utf8'),scenario=process.argv[2];
const start=source.indexOf('const analysis=result.analysis;'),end=source.indexOf('const warnings=result.warnings',start);
assert(start>=0&&end>start,'Must execute the actual agent submit renderer fragment');
const esc=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const context={esc};vm.createContext(context);
vm.runInContext('function render(result){'+source.slice(start,end)+'return analysisBlock;} globalThis.render=render;',context);
const analysis={available:true,period:'2026-09',actual:{net_cashflow:'-50.00'},evidence_counts:{entries:1},
 plan:{planned_inflow:'0.00',planned_outflow:'40.00'},
 breakdown:[{category_label:'办公行政',cost_center:'测试项目',actual:'50.00',planned:'40.00',difference:'-10.00'}],issues:[]};
if(scenario==='empty')Object.assign(analysis,{actual:{net_cashflow:'0.00'},evidence_counts:{entries:0},plan:null,breakdown:[]});
if(scenario==='unavailable')Object.assign(analysis,{available:false,actual:null,evidence_counts:null,plan:null,breakdown:[]});
if(scenario==='stale')analysis.available=false;
if(scenario==='missing-flag')delete analysis.available;
if(scenario==='string-flag')analysis.available='true';
if(scenario==='escaped')analysis.period='<img src=x onerror=bad()>';
const html=context.render({analysis});
if(['unavailable','stale','missing-flag','string-flag'].includes(scenario)){
 assert.equal(html,'','Unknown source must not infer known counts, amounts or absence of a plan');
}else if(scenario==='empty'){
 assert(html.includes('已确认收付款 0 笔'));assert(html.includes('本月尚未建立资金计划'));
 assert(html.includes('净现金流：0.00 元'));
}else{
 assert(html.includes('已确认收付款 1 笔'));assert(html.includes('实际 50.00 元'));
 assert(html.includes('计划流出 40.00 元'));assert(!html.includes('尚未建立资金计划'));
 if(scenario==='escaped'){assert(html.includes('&lt;img'));assert(!html.includes('<img'));}
}
console.log(JSON.stringify({scenario,passed:true,actual_render_fragment:true,real_browser:false,network_calls:0}));
'''


@pytest.mark.parametrize('scenario',['valid','empty','unavailable','stale','missing-flag','string-flag','escaped'])
def test_only_available_financial_projection_may_render_known_counts_and_plan(scenario):
    done=subprocess.run([os.environ['PRJ002_TEST_NODE_EXECUTABLE'],'-e',RUNNER,str(ROOT),scenario],
        capture_output=True,text=True,encoding='utf-8',timeout=20)
    assert done.returncode==0,done.stderr
    assert json.loads(done.stdout)==dict(scenario=scenario,passed=True,actual_render_fragment=True,
        real_browser=False,network_calls=0)
