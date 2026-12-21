"""Actual wage approval renderer; Node VM contracts are not browser evidence."""
import json
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = r'''
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const scenario=process.argv[2],source=fs.readFileSync(process.argv[1],'utf8');
const anchor='  function sharedAPI(){';assert.equal(source.split(anchor).length,2);
const title={},primary={},note={maxLength:1000},box={textContent:''};
const form={insertAdjacentHTML:(where,html)=>box.textContent=html};
const nodes={'#dialog-title':title,'#wf-action':form,'#wf-action > .note-block':box,
 '#wf-action button.primary':primary,'#wf-action [name="note"]':note};
const ctx={console,confirmCheck:'owner-checkbox',testCheck:'synthetic',realData:false,
 state:{page:'workflows',csrf:'synthetic',navigationGeneration:0},esc:v=>String(v??''),
 $:selector=>nodes[selector]||null,
 document:{addEventListener(){},querySelector(){return null;},querySelectorAll(){return[];}},
 openDialog:(text,html)=>{title.textContent=text;primary.textContent='记录本步完成';},notice(){},
 // The step form is the React page 'workflow-case-form': read the submit label, note limit and first note from its description.
 window:{ErpReact:{has:page=>page==='workflow-case-form',unmount(){},mount:(page,host,props)=>{primary.textContent=props.submit;
   note.maxLength=props.fields.find(f=>f.name==='note').maxLength;box.textContent=(props.notes.find(n=>n.block)||{}).text||'';}}}};
vm.createContext(ctx);
vm.runInContext(source.replace(anchor,'  globalThis.h10={s,caseAction,matchingSubjects,subjectChoices};\n'+anchor),ctx);
const h=ctx.h10;h.s.domain='people';
const steps=['prepare','reconcile','archive'].map(key=>({key,title:key,action:'people.payroll_'+key}));
const spec={code:'H10-PAYROLL',steps,materials:[]};
h.s.case={id:'fictional-case',business_check:{},data:{definition:spec,binding:{kind:'people_payroll',label:'测试工资批次'}}};
if(['prepare','reconcile','archive'].includes(scenario)){
 h.caseAction('complete_step',scenario);
 assert.equal(title.textContent,'核对并保存工资资料');
 assert.equal(primary.textContent,'确认并保存本步');
 assert.equal(note.maxLength,500);
 assert(box.textContent.includes('保存')&&!box.textContent.includes('只保存本次核对依据'));
}else{
 const rows=[{id:'payroll:one',kind:'people_payroll',label:'月度工资'},{id:'employee:one',kind:'employee',label:'员工'}];
 const selected=h.matchingSubjects(rows,spec);assert.deepEqual(Array.from(selected,r=>r.id),['payroll:one']);
 if(scenario==='subject-copy')assert(JSON.stringify(h.subjectChoices(selected,'',spec)).includes('请选择本次工资资料批次'));
 else assert.deepEqual(Array.from(h.matchingSubjects(rows,{code:'B-08',steps:[]}),r=>r.id),['employee:one']);
}
process.stdout.write(JSON.stringify({result:'PASS',scenario,not_a_browser:true}));
'''


@pytest.mark.parametrize('scenario', ['prepare', 'reconcile', 'archive', 'subject-copy', 'subject-filter'])
def test_payroll_UI_explains_approved_native_writes_and_selects_only_payroll(scenario):
    node = shutil.which('node')
    assert node, 'Existing Node.js is required for UI regression.'
    result = subprocess.run([node, '-e', SCRIPT, str(ROOT / 'web/workflows.js'), scenario],
        capture_output=True, text=True, encoding='utf-8', timeout=15)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)['result'] == 'PASS'
