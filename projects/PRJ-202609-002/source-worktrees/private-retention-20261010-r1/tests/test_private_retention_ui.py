"""Actual UI settings fragments, not synthetic screenshots or substitute markup."""
import os
from pathlib import Path
import json,subprocess
import pytest

@pytest.mark.parametrize('module',['private_people.js','private_candidates.js'])
@pytest.mark.parametrize('scenario',['empty','stored','escaped'])
def test_actual_settings_fields_are_explicit_plain_and_escaped(module,scenario):
    program=r'''
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const source=fs.readFileSync(process.argv[1],'utf8'),scenario=process.argv[2];
const begin=source.indexOf('  function retentionFields('),end=source.indexOf('  function retentionForm(',begin);
assert.ok(begin>0&&end>begin,'actual private page needs complete retention controls');
const esc=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const ctx={esc};vm.createContext(ctx);vm.runInContext(source.slice(begin,end),ctx);
const data=scenario==='stored'?{purpose:'测试面试核对',basis:'consent',basis_reference:'测试已核对同意材料',retain_until:'2029-09-14',consent_confirmed:true}:
 scenario==='escaped'?{purpose:'<img src=x>',basis_reference:'<script>evil</script>',retain_until:'" onfocus="evil'}:{};
const html=vm.runInContext('retentionFields',ctx)(data);
for(const name of ['private_purpose','private_basis','private_basis_reference','private_retain_until','private_consent'])assert.ok(html.includes('name="'+name+'"'));
for(const phrase of ['使用用途','保管依据','依据材料','保管到','同意'])assert.ok(html.includes(phrase));
if(scenario==='stored'){assert.ok(html.includes('2029-09-14')&&html.includes('测试面试核对'));assert.ok(html.includes('checked'));}
if(scenario==='escaped'){assert.ok(!html.includes('<img')&&!html.includes('<script>'));assert.ok(html.includes('&lt;img'));}
assert.ok(!html.includes('content_base64')&&!html.includes('幂等键'));
process.stdout.write(JSON.stringify({state:'PASS',scenario}));
'''
    path=Path(__file__).parents[1]/'web'/module
    result=subprocess.run([os.environ.get('PRJ002_TEST_NODE_EXECUTABLE','C:/nvm4w/nodejs/node.exe'),'-e',program,str(path),scenario],
        capture_output=True,text=True,encoding='utf-8',timeout=20)
    assert result.returncode==0,result.stderr
    assert json.loads(result.stdout)=={'state':'PASS','scenario':scenario}
