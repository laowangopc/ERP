"""Synthetic adversarial response contracts. Only httpx.MockTransport is used."""
import json
import math

import httpx
import pytest

from agents.local_workflow_model import AdvisorUnavailable,LocalWorkflowModel
from agents.cloud_workflow_model import CloudWorkflowModel
from production.model_gateway import ModelGateway,ModelRequest,ProviderConfig,ProviderResponseError
from production.usage_ledger import UsageLedger,UsageBudget

KEY='synthetic-not-a-real-provider-credential'
MARKER='PRIVATE-SYNTHETIC-RESPONSE-MUST-NOT-LEAK'
DOMAINS=('finance','legal','people','admin')

def envelope(content,extra=''):
    return ('{"choices":[{"message":{"role":"assistant","content":'+json.dumps(content,ensure_ascii=True)+
        '},"finish_reason":"stop"}],"usage":{"prompt_tokens":5,"completion_tokens":5,"total_tokens":10}'+extra+'}').encode('utf-8')

def transport(raw,seen):
    def reply(request):
        seen.append(request)
        return httpx.Response(200,content=raw,headers={'content-type':'application/json'})
    return httpx.MockTransport(reply)

def config():return ProviderConfig(provider='siliconflow',api_key=KEY,cloud_domains=DOMAINS)

FIELD=json.dumps(dict(value='合成原文',confidence=.99,evidence=[dict(page=1,text='合成依据')]),ensure_ascii=True)
EXTRACTION='{"fields":{"label":'+FIELD+'},"warnings":[]}'

@pytest.mark.parametrize('case',['fields','escaped-fields','confidence','outer-choices','outer-usage',
    'nested-ignored','nan','infinity','negative-infinity','overflow','surrogate','depth'])
def test_extraction_rejects_ambiguous_or_nonstandard_json_without_leaking(case):
    content=EXTRACTION;extra=''
    if case=='fields':content='{"fields":{},'+EXTRACTION[1:]
    elif case=='escaped-fields':content='{"\\u0066ields":{},'+EXTRACTION[1:]
    elif case=='confidence':content=EXTRACTION.replace('"confidence": 0.99','"confidence":0.01,"confidence":0.99')
    elif case=='outer-choices':extra=',"choices":[{"message":{"content":'+json.dumps(EXTRACTION)+'}}]'
    elif case=='outer-usage':extra=',"usage":{"total_tokens":10}'
    elif case=='nested-ignored':extra=',"metadata":{"value":"'+MARKER+'","value":"overwritten"}'
    elif case in ('nan','infinity','negative-infinity','overflow'):
        extra=',"metadata":'+{'nan':'NaN','infinity':'Infinity','negative-infinity':'-Infinity','overflow':'1e999'}[case]
    elif case=='surrogate':extra=',"metadata":"\\ud800"'
    else:extra=',"metadata":'+'['*80+'0'+']'*80
    seen=[];gateway=ModelGateway(config(),transport=transport(envelope(content,extra),seen))
    with pytest.raises(ProviderResponseError) as error:
        gateway.complete(ModelRequest(kind='text',domain='legal',prompt='提取合成标题',content='合成内容',allow_cloud=True))
    assert len(seen)==1 and MARKER not in str(error.value) and KEY not in str(error.value)


def result(method):
    if method=='plan':return dict(tool='admin.review_checks',focus=None,confidence='high')
    if method=='read':return dict(answer='合成核对提示',next_steps=[],warnings=[],confidence='high',evidence_indexes=[0])
    if method=='knowledge':return dict(answer='合成制度摘录',citation_indexes=[0],warnings=[],confidence='high')
    if method=='intent':return dict(intent='read-review',confidence='high',needs_clarification=False)
    return dict(template_id='synthetic-template',confidence='high',needs_clarification=False)

def invoke(model,method):
    if method=='plan':return model.plan_read_tool('admin','查询当前事项',has_case=False,allow_cloud=True)
    if method=='read':return model.answer_read_tool('admin','查询当前事项',context={'summary':'合成摘要'},evidence_count=1,allow_cloud=True)
    if method=='knowledge':return model.answer_knowledge('如何更新制度',[dict(title='合成制度',excerpt='核对后更新。',
        citation='98-公司共享信息/知识库/12-知识治理与更新SOP.md:7',version='v1',as_of='2026-10-16',status='D')],allow_cloud=True)
    if method=='intent':return model.classify_intent('admin','查询当前事项',allowed_intents=['read-review'],allow_cloud=True)
    return model.suggest('admin','申请办理合成事项',[dict(id='synthetic-template',data=dict(status='active',revision=1,
        definition=dict(name='合成事项',purpose='仅核对合成资料',steps=[dict(title='人工核对')])) )],allow_cloud=True)

def advisor(kind,raw,tmp_path):
    seen=[];mock=transport(raw,seen)
    if kind=='local':return LocalWorkflowModel('http://127.0.0.1:19437','synthetic-model',transport=mock),seen,None
    ledger=UsageLedger(tmp_path/'usage.jsonl')
    gateway=ModelGateway(config(),transport=mock,usage_ledger=ledger,
        usage_budget=UsageBudget(ledger,max_calls=2,max_total_tokens=200000,reserve_tokens=256))
    return CloudWorkflowModel(gateway),seen,ledger

@pytest.mark.parametrize('kind',['local','cloud'])
@pytest.mark.parametrize('method',['plan','read','knowledge','intent','suggest'])
@pytest.mark.parametrize('ambiguous',['literal','escaped'])
def test_every_semantic_path_rejects_duplicate_confidence(tmp_path,kind,method,ambiguous):
    valid=json.dumps(result(method),ensure_ascii=True)
    key='confidence' if ambiguous=='literal' else '\\u0063onfidence'
    content='{"'+key+'":"low",'+valid[1:]
    model,seen,ledger=advisor(kind,envelope(content),tmp_path)
    with pytest.raises(AdvisorUnavailable):invoke(model,method)
    assert len(seen)==1
    if ledger is not None:
        assert ledger.usage_summary()['entries']==1 and ledger.usage_summary()['total_tokens']==10

@pytest.mark.parametrize('kind',['local','cloud'])
@pytest.mark.parametrize('case',['duplicate-envelope','nan','overflow','surrogate','depth'])
def test_semantic_envelope_is_strict_even_in_ignored_metadata(tmp_path,kind,case):
    content=json.dumps(result('knowledge'))
    extra={'duplicate-envelope':',"usage":{"prompt_tokens":5,"completion_tokens":5,"total_tokens":10}',
        'nan':',"metadata":NaN','overflow':',"metadata":1e999',
        'surrogate':',"metadata":"\\ud800"','depth':',"metadata":'+'['*80+'0'+']'*80}[case]
    model,seen,ledger=advisor(kind,envelope(content,extra),tmp_path)
    with pytest.raises(AdvisorUnavailable):invoke(model,'knowledge')
    assert len(seen)==1
    if ledger is not None:assert ledger.usage_summary()['entries']==1

@pytest.mark.parametrize('kind',['local','cloud'])
@pytest.mark.parametrize('method',['plan','read','knowledge','intent','suggest'])
def test_valid_semantic_responses_still_work_and_remain_read_only(tmp_path,kind,method):
    model,seen,ledger=advisor(kind,envelope(json.dumps(result(method),ensure_ascii=False)),tmp_path)
    value=invoke(model,method)
    assert value is not None and len(seen)==1
    if method=='suggest':assert value['mutated'] is False and value['requires_human_confirmation'] is True
    if ledger is not None:assert ledger.usage_summary()['entries']==1

def test_shared_json_contract_covers_scalar_boundaries_and_never_repairs_input():
    from core.strict_json import loads
    assert loads('{"值":0,"flag":false,"empty":null}')=={'值':0,'flag':False,'empty':None}
    assert loads(b'{"n":1.25}')=={'n':1.25}
    assert loads('"\\ud83d\\ude00"')=='😀'
    for raw in ('{"a":1,"a":2}','{"\\u0061":1,"a":2}','NaN','Infinity','-Infinity','1e999',
                '"\\ud800"','{"a":"\\udfff"}','true false','```json\n{}\n```','['*80+'0'+']'*80):
        with pytest.raises(ValueError):loads(raw)


def test_shared_decoder_is_an_explicit_packaged_runtime_input():
    import ast
    from pathlib import Path
    tree=ast.parse((Path(__file__).absolute().parents[1]/'scripts/Build-Integration.py').read_text(encoding='utf-8'))
    assignment=next(node for node in tree.body if isinstance(node,ast.Assign)
        and any(isinstance(target,ast.Name) and target.id=='CURRENT_TREE_RUNTIME_SOURCES' for target in node.targets))
    assert 'core/strict_json.py' in {node.args[0].value for node in assignment.value.elts}
