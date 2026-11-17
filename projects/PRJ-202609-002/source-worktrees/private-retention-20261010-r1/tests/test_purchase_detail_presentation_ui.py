"""Execute the actual UI against synthetic API/DOM hosts, not browser acceptance."""
import json
import os
from pathlib import Path
import subprocess
import unittest


ROOT = Path(__file__).absolute().parents[1]
RUNNER = r'''
'use strict';
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const root=process.argv[1],scenario=process.argv[2],argument=process.argv[3];
const handlers={},dialogs=[],calls=[],notices=[];
const esc=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const summary=rows=>rows.map(([key,value])=>`<p>${esc(key)}：${esc(value)}</p>`).join('');
const node={innerHTML:'',insertAdjacentHTML(position,html){this.innerHTML+=html;if(dialogs.length)dialogs.at(-1).html+=html;}};
const state={selected:null,records:{admin:[],people:[],legal:[]}};
const context={console,esc,summary,state,confirmCheck:'<input name="confirmed" type="checkbox">',
  categories:{purchase:'采购',asset:'资产',request:'行政事项'},statuses:{archived:'已归档',receiving:'分批验收中'},
  document:{addEventListener:(name,handler)=>(handlers[name]??=[]).push(handler),querySelectorAll:()=>[]},
  $:()=>node,notice:(...values)=>notices.push(values),openDialog:(title,html)=>dialogs.push({title,html}),
  SealUI:{open:id=>calls.push(['seal',id])},DocumentUI:{open:id=>calls.push(['document',id])},
  MeetingUI:{open:id=>calls.push(['meeting',id])},RenewalUI:{open:id=>calls.push(['renewal',id])},
  ErpAttributionUI:{mount:async(kind,id,host,version,active)=>{
    assert.equal(kind,'purchase');assert.equal(id,'synthetic-purchase');assert.equal(version,1);
    assert.equal(host,node);assert.equal(typeof active,'function');
  }},
  ServiceRequestUI:{open:id=>calls.push(['service',id])},PurchaseUI:{open:id=>calls.push(['purchase',id])}};
vm.createContext(context);
async function route(){
  const source=fs.readFileSync(root+'/web/app.js','utf8');
  const start=source.indexOf('function showDetail('),end=source.indexOf('\nfunction selected()',start);
  assert(start>=0&&end>start);
  vm.runInContext(source.slice(start,end)+'\nglobalThis.show=showDetail;',context);
  let row={id:'synthetic-purchase',kind:'purchase',data:{title:'测试采购',code:'TEST-PURCHASE',status:argument,amount:'123.45',procurement:{revision:1}}};
  if(scenario==='legacy')delete row.data.procurement;
  if(scenario==='null-legacy')row.data.procurement=null;
  if(scenario==='other')row={...row,kind:'asset'};
  if(scenario==='seal')row={...row,kind:'seal'};
  state.records.admin=scenario==='missing'?[]:[row];
  context.show('admin',row.id);
  if(scenario==='typed'){
    assert.deepEqual(calls,[['purchase',row.id]]);
    assert.equal(dialogs.length,0,'Do not render the unrelated generic result field');
    assert.equal(state.selected,null,'The dedicated UI owns its own selection');
  }else if(scenario==='missing'){
    assert.equal(calls.length,0);assert.equal(dialogs.length,0);assert.equal(notices.length,1);
  }else if(scenario==='seal')assert.deepEqual(calls,[['seal',row.id]]);
  else{
    assert.equal(calls.length,0);assert.equal(dialogs.length,1);
    assert.equal(state.selected.id,row.id);
    if(scenario!=='other')assert(dialogs[0].html.includes('data-purchase="open"'));
  }
}
function fixture(){
  const lines=[['asset','测试办公电脑','单件资产'],['consumable','测试打印纸','耗材'],['service','测试安装服务','服务']]
    .map(([line_id,description])=>({line_id,description,category:line_id,specification:'测试验收要求',quantity:'1',unit:'件',estimated_unit_price:'1.00'}));
  const receipt={id:'receipt-synthetic',reference:'测试验收凭据',occurred_on:'2026-10-17',note:'测试到货',evidence_ids:[],
    lines:lines.map(line=>({line_id:line.line_id,accepted:'1',rejected:'0',unit_price:'1.00',accepted_value:'1.00',asset_ids:[]}))};
  const procurement={revision:1,purpose:'测试专用采购用途',budget:'3.00',lines,quotes:[],selection:null,approval:null,order:null,
    receipts:[receipt],returns:[],waivers:[],receipt_corrections:[],references:[],stock_postings:[],order_changes:[],plans:[],history:[],delivery_history:[],financial_status:'settled'};
  return {purchase:{id:'synthetic-purchase',version:1,kind:'purchase',data:{title:'测试采购专页',code:'TEST-PURCHASE',status:'archived',amount:'3.00',procurement}},
    originals:[{id:'proof-synthetic',filename:'测试采购依据.txt',reason:'测试凭据'}],totals:{accepted_value:'3.00',lines:Object.fromEntries(lines.map(line=>[line.line_id,{accepted:'1',returned:'0',corrected:'0',net:'1',waived:'0',remaining:'0'}]))},
    current_order:null,reference_checks:[],finance:{settled_current:true,expected:'3.00',net_paid:'3.00',difference:'0.00'}};
}
async function presentation(){
  const result=fixture(),data=result.purchase.data.procurement;
  if(scenario==='history'){
    data.stock_postings=[{receipt_id:'receipt-synthetic',line_id:'consumable',stock_id:'stock-synthetic',quantity:'1'}];
    data.returns=[{receipt_id:'receipt-synthetic',reference:'测试退货',note:'测试说明',evidence_ids:[],lines:[{line_id:'asset',quantity:'0'}]}];
    data.waivers=[{approval_reference:'测试取消',note:'测试说明',evidence_ids:[],lines:[{line_id:'service',quantity:'0'}]}];
    data.receipt_corrections=[{receipt_id:'receipt-synthetic',reference:'测试更正',occurred_on:'2026-10-17',approval_reference:'测试核准',note:'测试说明',evidence_ids:[],lines:[{line_id:'consumable',quantity:'0'}]}];
  }
  if(scenario==='escaping'){
    data.lines[0].description='测试<img src=x onerror=unsafe()>';
    data.receipts[0].lines.push({line_id:'missing-line',accepted:'1',rejected:'0',unit_price:'1.00',accepted_value:'1.00',asset_ids:[]});
  }
  const before=JSON.stringify(result),reads=[];
  context.api=async(path,body)=>{
    assert.equal(body,undefined,'Presentation cannot write business records');reads.push(path);
    if(path==='/api/admin/purchases/synthetic-purchase')return result;
    if(path==='/api/admin/stock')return[];
    throw Error('Unexpected API: '+path);
  };
  vm.runInContext(fs.readFileSync(root+'/web/purchases.js','utf8')+'\nglobalThis.purchase=PurchaseUI;',context);
  await context.purchase.open('synthetic-purchase');
  assert.deepEqual(reads,['/api/admin/purchases/synthetic-purchase','/api/admin/stock']);
  const html=dialogs.at(-1).html;
  if(scenario==='headings'){
    for(const [id,name,kind] of [['asset','测试办公电脑','单件资产'],['consumable','测试打印纸','耗材'],['service','测试安装服务','服务']]){
      assert(html.includes(`<h3>${name} · ${kind}</h3>`),name+' should have its business type');
      assert(html.includes('明细编号：'+id));
      assert(!html.includes(`<h3>${name} · ${id}</h3>`));
    }
    assert(html.includes('财务核对已确认'));assert(html.includes('待核对差额：0.00 元'));
    assert(!html.includes('办理结果：尚未登记'));
  }
  if(scenario==='history'){
    assert(html.includes('测试验收凭据 · 测试打印纸（明细编号：consumable） · 登记入库'));
    assert(html.includes('测试办公电脑（明细编号：asset）：实收'));
    assert(html.includes('测试办公电脑（明细编号：asset）：0'));
    assert(html.includes('测试安装服务（明细编号：service）：0'));
    assert(html.includes('测试打印纸（明细编号：consumable）：减少 0'));
  }
  if(scenario==='escaping'){
    assert(html.includes('测试&lt;img src=x onerror=unsafe()&gt;（明细编号：asset）：实收'));
    assert(!html.includes('<img src=x'));
    assert(html.includes('待核对明细（明细编号：missing-line）：实收'));
  }
  if(['return-form','correction-form','stock-form'].includes(scenario)){
    const action={'return-form':'return','correction-form':'correct-receipt','stock-form':'post-stock'}[scenario];
    const b={dataset:{purchase:action,id:'receipt-synthetic'},isConnected:true,closest:()=>null};
    await handlers.click[0]({target:{closest:()=>b}});
    assert.equal(notices.length,0,JSON.stringify(notices));
    const form=dialogs.at(-1).html;
    if(scenario==='stock-form'){
      assert(form.includes('测试打印纸（明细编号：consumable） · 净实收'));
      assert(form.includes('<option value="0" selected>'));
      assert(form.includes('name="receipt_id" value="receipt-synthetic"'));
      assert(form.includes('name="line_id" value="consumable"'));
    }else{
      assert(form.includes('测试办公电脑（明细编号：asset） · 原批实收'));
      assert(form.includes('data-line="asset"'),'Keep the API identifier unchanged');
      assert(form.includes('value="receipt-synthetic"'));
    }
  }
  assert.equal(JSON.stringify(result),before,'Display must not mutate source records or identifiers');
}
(async()=>{
  if(['typed','legacy','null-legacy','missing','other','seal'].includes(scenario))await route();
  else await presentation();
  console.log(JSON.stringify({scenario,passed:true,real_browser:false,real_network_calls:0,business_writes:0}));
})().catch(error=>{console.error(error);process.exitCode=1;});
'''


class PurchaseDetailPresentationTests(unittest.TestCase):
    def run_ui(self, scenario, argument=""):
        node = Path(os.environ["PRJ002_TEST_NODE_EXECUTABLE"])
        result = subprocess.run(
            [str(node), "-e", RUNNER, str(ROOT), scenario, argument],
            capture_output=True, text=True, encoding="utf-8", timeout=20,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), dict(
            scenario=scenario, passed=True, real_browser=False,
            real_network_calls=0, business_writes=0,
        ))

    def test_typed_purchases_open_their_dedicated_view_in_all_lifecycle_states(self):
        for status in ("requested", "approved", "ordered", "receiving", "received", "archived", "cancelled"):
            with self.subTest(status=status):
                self.run_ui("typed", status)

    def test_legacy_and_unrelated_detail_routes_remain_available(self):
        for scenario in ("legacy", "null-legacy", "other", "seal", "missing"):
            with self.subTest(scenario=scenario):
                self.run_ui(scenario, "requested")

    def test_item_headings_use_business_types_and_explicit_identifier_labels(self):
        self.run_ui("headings")

    def test_receipts_returns_waivers_corrections_and_stock_retain_named_identifiers(self):
        self.run_ui("history")

    def test_missing_historical_item_has_a_safe_label_and_descriptions_are_escaped(self):
        self.run_ui("escaping")

    def test_return_form_names_items_without_changing_api_identifiers(self):
        self.run_ui("return-form")

    def test_receipt_correction_form_names_items_without_changing_api_identifiers(self):
        self.run_ui("correction-form")

    def test_legacy_stock_form_names_items_without_changing_selected_identifiers(self):
        self.run_ui("stock-form")


if __name__ == "__main__":
    unittest.main(verbosity=2)
