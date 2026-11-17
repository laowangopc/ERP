"""Execute the shipped strict Node codec, including incident-specific rejection."""
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import pytest

CASE='11111111-1111-4111-8111-111111111111'
INCIDENT='22222222-2222-4222-8222-222222222222'


@pytest.mark.parametrize('change',['valid','foreign-id','extra-root','bad-count','wrong-version',
                                  'private-note','duplicate-id','bad-step','bad-source'])
def test_actual_scoped_codec_checks_incident_metadata_without_accepting_private_or_foreign_fields(change):
    node=os.environ['PRJ002_TEST_NODE_EXECUTABLE']
    module=Path(__file__).parents[1]/'agents/harness_runtime/scoped-tools.mjs'
    body={'format':'function-harness-case-guide/1','domain':'admin','case_id':CASE,'case_version':2,
        'case_status':'active','source_token':'a'*64,'synthetic':True,'mutated':False,
        'requires_human_confirmation':True,'view':'context','missing_fields':[],
        'steps':[{'key':'review','title':'合成核对','status':'pending','ready':True,'blockers':[]}],
        'evidence':[{'kind':'workflow_case','id':CASE,'key':'','version':2},
                    {'kind':'workflow_incident','id':INCIDENT,'key':'review','version':3}],
        'answer':'仍有异常需要本人核对。','incident_check':{'total_count':1,'unresolved_count':1,
            'omitted_count':0,'source_token':'b'*64,'items':[{'id':INCIDENT,'version':3,
                'status':'open','step':'review','needs_resolution_review':True}]}}
    if change=='foreign-id':body['evidence'][1]['id']='33333333-3333-4333-8333-333333333333'
    elif change=='extra-root':body['original_file']='private file'
    elif change=='bad-count':body['incident_check']['unresolved_count']=2
    elif change=='wrong-version':body['evidence'][1]['version']=2
    elif change=='private-note':body['incident_check']['items'][0]['note']='private note'
    elif change=='duplicate-id':
        body['incident_check']['total_count']=body['incident_check']['unresolved_count']=2
        body['incident_check']['items'].append(deepcopy(body['incident_check']['items'][0]))
    elif change=='bad-step':body['incident_check']['items'][0]['step']='another-case-step'
    elif change=='bad-source':body['incident_check']['source_token']='not-a-source-hash'
    script="""import {ScopedCaseClient} from %s;
const value=%s;let requests=0;
const client=new ScopedCaseClient({origin:'http://127.0.0.1:50124',domain:'admin',caseId:%s,
 token:'synthetic-private-read-capability-only',synthetic:true,fetch:async()=>{requests++;
 return new Response(JSON.stringify(value),{headers:{'content-type':'application/json'}});}});
let accepted=false;try{await client.request('context',{});accepted=true;}catch{}
if(accepted!==%s||requests!==1)throw new Error('Strict incident codec invariant failed');
process.stdout.write('PASS');"""%(json.dumps(module.as_uri()),json.dumps(body,ensure_ascii=False),json.dumps(CASE),
                                 'true' if change=='valid' else 'false')
    result=subprocess.run([node,'--input-type=module','-e',script],capture_output=True,text=True,
                          encoding='utf-8',timeout=15)
    assert result.returncode==0,result.stderr
    assert result.stdout=='PASS'
