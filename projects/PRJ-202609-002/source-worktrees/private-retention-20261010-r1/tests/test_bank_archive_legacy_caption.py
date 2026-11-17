"""Actual bank caption expression must accept old alias rows and empty previews."""
import os
import json, subprocess
from pathlib import Path


def test_legacy_and_registered_account_caption_preview_selection():
    script = r'''
const fs=require('fs');
const text=fs.readFileSync(process.argv[1],'utf8');
const expression=text.match(/^\s*const accountCaption=(.+);$/m)[1];
const cases=[
 [{preview:null,batch:{data:{}}},{account:'legacy'},null],
 [{preview:{},batch:{data:{}}},{account:'legacy'},null],
 [{preview:{account_snapshot:null},batch:{data:{}}},{account:'legacy'},null],
 [{preview:{account_snapshot:{id:'a',name:'preview'}},batch:{data:{account_snapshot:{id:'a',name:'batch'}}}},{account:'registered',account_id:'a'},'preview'],
 [{preview:{account_snapshot:{id:'b',name:'wrong'}},batch:{data:{account_snapshot:{id:'a',name:'batch'}}}},{account:'registered',account_id:'a'},'batch'],
 [{preview:null,batch:{data:{account_snapshot:{id:'a',name:'batch'}}}},{account:'registered',account_id:'a'},'batch']
];
const results=[];
for(const [s,f,expected] of cases){
 let seen;
 const FinanceAccountsUI={caption:(facts,snapshot)=>{seen=snapshot?.name??null;return facts.account;}};
 const caption=new Function('s','FinanceAccountsUI','return ('+expression+');')(s,FinanceAccountsUI);
 const result=caption(f);if(result!==f.account||seen!==expected)throw new Error('Wrong account preview selection');
 results.push({account:result,snapshot:seen});
}
process.stdout.write(JSON.stringify(results));
'''
    source = Path(__file__).resolve().parents[1]/'web/bank.js'
    result = subprocess.run([os.environ.get('PRJ002_TEST_NODE_EXECUTABLE','C:/nvm4w/nodejs/node.exe'),'-e',script,str(source)],capture_output=True,text=True,encoding='utf-8')
    assert result.returncode == 0, result.stdout+result.stderr
    values = json.loads(result.stdout)
    assert len(values) == 6 and [v['snapshot'] for v in values] == [None,None,None,'preview','batch','batch']
