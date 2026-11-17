"""Durable production extraction admission, settlement and fallback, mock requests only."""
from concurrent.futures import ThreadPoolExecutor
import json
from threading import Event

import httpx
import pytest

from production.model_gateway import DataPolicyError,ModelGateway,ModelRequest,ProviderConfig,ProviderResponseError
from production.usage_ledger import UsageBudget,UsageLedger,UsageLedgerError

KEY='synthetic-not-a-provider-secret'
PRIVATE='合成原文不得进入台账'
DOMAINS=('finance','legal','people','admin')
USAGE=dict(prompt_tokens=6,completion_tokens=4,total_tokens=10)

def request(kind='text',domain='finance',**options):
    values=dict(kind=kind,domain=domain,prompt=PRIVATE,
        content=b'synthetic-image' if kind=='vision' else PRIVATE,
        mime_type='image/png' if kind=='vision' else 'text/plain',allow_cloud=True)
    return ModelRequest(**(values|options))

def payload(*,usage=USAGE,content=None):
    if content is None:content=json.dumps(dict(fields={'label':dict(value='合成结果',confidence=.99,
        evidence=[dict(page=1,text=PRIVATE)])},warnings=[]))
    return dict(choices=[dict(message=dict(content=content))],usage=usage)

def gateway(ledger,handler,*,calls=1,tokens=100000,reserve=256):
    budget=UsageBudget(ledger,max_calls=calls,max_total_tokens=tokens,reserve_tokens=reserve)
    return ModelGateway(ProviderConfig(provider='siliconflow',api_key=KEY,cloud_domains=DOMAINS,
        fallback_model='synthetic/fallback',max_response_bytes=16384),
        transport=httpx.MockTransport(handler),usage_ledger=ledger,usage_budget=budget)

def rows(ledger):return [json.loads(line) for line in ledger.path.read_text(encoding='utf-8').splitlines()]

@pytest.mark.parametrize('kind',['text','vision'])
@pytest.mark.parametrize('failure',['timeout','network','http429','outer-json','body-json','oversize'])
def test_failed_request_is_admitted_before_io_and_cannot_repeat(tmp_path,kind,failure):
    ledger=UsageLedger(tmp_path/'usage.jsonl');seen=[];before=[]
    def reply(req):
        seen.append(req);before.append(ledger.usage_summary()['entries'])
        if failure=='timeout':raise httpx.ReadTimeout(PRIVATE,request=req)
        if failure=='network':raise httpx.ConnectError(PRIVATE,request=req)
        if failure=='http429':return httpx.Response(429,json={'error':PRIVATE})
        if failure=='outer-json':return httpx.Response(200,content=b'{"choices":',headers={'content-type':'application/json'})
        if failure=='oversize':return httpx.Response(200,content=b'x'*20000,headers={'content-type':'application/json'})
        return httpx.Response(200,json=payload(content='{"fields":'))
    model=gateway(ledger,reply)
    for _ in range(2):
        with pytest.raises(ProviderResponseError) as error:model.complete(request(kind))
        assert KEY not in str(error.value) and PRIVATE not in str(error.value)
    assert len(seen)==1 and before==[1]
    summary=ledger.usage_summary();assert summary['entries']==1
    assert rows(ledger)[0]['kind']==kind
    assert KEY not in ledger.path.read_text(encoding='utf-8') and PRIVATE not in ledger.path.read_text(encoding='utf-8')

@pytest.mark.parametrize('kind',['text','vision'])
@pytest.mark.parametrize('domain',DOMAINS)
def test_success_settles_once_preserving_legacy_history_and_request_kind(tmp_path,kind,domain):
    ledger=UsageLedger(tmp_path/'usage.jsonl')
    ledger.record(request_hash='a'*64,domain='finance',kind='text',provider='siliconflow',model='synthetic/old',
        attempted_models=('synthetic/old',),fallback_used=False,usage={'total_tokens':5})
    seen=[]
    def reply(req):
        seen.append(ledger.usage_summary()['entries'])
        return httpx.Response(200,json=payload())
    result=gateway(ledger,reply,calls=2).complete(request(kind,domain))
    assert result.usage==USAGE and seen==[2]
    data=rows(ledger);assert len(data)==3 and data[1]['event_type']=='attempt-reserved'
    assert data[1]['domain']==domain and data[1]['kind']==kind
    assert data[2]['event_type']=='attempt-settled' and data[2]['attempt_hash']==data[1]['event_hash']
    summary=ledger.usage_summary()
    assert summary['entries']==2 and summary['total_tokens']==15 and summary['budget_tokens']==15 and summary['unsettled_calls']==0

@pytest.mark.parametrize('usage',[None,{},dict(total_tokens=9),dict(prompt_tokens=4,completion_tokens=5)])
def test_incomplete_usage_keeps_conservative_reservation_without_invention(tmp_path,usage):
    ledger=UsageLedger(tmp_path/'usage.jsonl');seen=[]
    def reply(req):seen.append(req);return httpx.Response(200,json=payload(usage=usage))
    model=gateway(ledger,reply)
    result=model.complete(request())
    assert result.usage==(usage or {})
    summary=ledger.usage_summary();data=rows(ledger)
    assert summary['entries']==1 and summary['unsettled_calls']==1 and summary['total_tokens']==0
    assert len(data)==1 and data[0]['event_type']=='attempt-reserved' and data[0]['usage']=={}
    assert summary['budget_tokens']==data[0]['reserved_tokens']>=3072
    with pytest.raises(ProviderResponseError):model.complete(request())
    assert len(seen)==1

@pytest.mark.parametrize('usage',[dict(prompt_tokens=6,completion_tokens=4,total_tokens=11),
    dict(prompt_tokens=6,completion_tokens=4,total_tokens=True),['not-an-object'],dict(total_tokens=-1)])
def test_invalid_usage_is_counted_and_never_triggers_fallback(tmp_path,usage):
    ledger=UsageLedger(tmp_path/'usage.jsonl');seen=[]
    def reply(req):seen.append(req);return httpx.Response(200,json=payload(usage=usage))
    with pytest.raises(ProviderResponseError):gateway(ledger,reply,calls=4).complete(request(allow_fallback=True))
    assert len(seen)==1
    assert ledger.usage_summary()['entries']==ledger.usage_summary()['unsettled_calls']==1

@pytest.mark.parametrize('kind',['text','vision'])
def test_fallback_is_counted_per_transport_and_success_is_not_double_recorded(tmp_path,kind):
    ledger=UsageLedger(tmp_path/'usage.jsonl');seen=[]
    def reply(req):
        seen.append(json.loads(req.content)['model'])
        return httpx.Response(503,json={'error':'synthetic'}) if len(seen)==1 else httpx.Response(200,json=payload())
    model=gateway(ledger,reply,calls=2)
    result=model.complete(request(kind,allow_fallback=True))
    assert seen==[model.config.vision_model if kind=='vision' else model.config.reasoning_model,'synthetic/fallback']
    assert result.fallback_used and result.attempted_models==tuple(seen)
    data=rows(ledger);assert len(data)==3 and [row['model'] for row in data if row['event_type']=='attempt-reserved']==seen
    summary=ledger.usage_summary()
    assert summary['entries']==2 and summary['unsettled_calls']==1 and summary['total_tokens']==10
    assert summary['budget_tokens']==10+data[0]['reserved_tokens']

def test_actual_primary_usage_can_refuse_fallback_before_second_io(tmp_path):
    ledger=UsageLedger(tmp_path/'usage.jsonl');seen=[]
    def reply(req):
        seen.append(req)
        return httpx.Response(200,json=payload(usage=dict(prompt_tokens=9800,completion_tokens=100,total_tokens=9900),content='{"fields":'))
    with pytest.raises(ProviderResponseError):gateway(ledger,reply,calls=2,tokens=10000).complete(request(allow_fallback=True))
    assert len(seen)==1 and ledger.usage_summary()['entries']==1 and ledger.usage_summary()['total_tokens']==9900

@pytest.mark.parametrize('point',['reserve','settle','after-reserve','after-settle'])
def test_accounting_failure_is_fatal_not_a_reason_for_automatic_fallback(tmp_path,monkeypatch,point):
    ledger=UsageLedger(tmp_path/'usage.jsonl');seen=[]
    method='reserve_attempt' if point.endswith('reserve') else 'settle_attempt'
    original=getattr(ledger,method)
    def broken(*args,**kwargs):
        if point.startswith('after-'):original(*args,**kwargs)
        raise UsageLedgerError(PRIVATE)
    monkeypatch.setattr(ledger,method,broken)
    def reply(req):seen.append(req);return httpx.Response(200,json=payload())
    with pytest.raises(ProviderResponseError) as error:gateway(ledger,reply,calls=3).complete(request(allow_fallback=True))
    assert len(seen)==(0 if method=='reserve_attempt' else 1)
    assert PRIVATE not in str(error.value)

@pytest.mark.parametrize('binding',['missing','different-file','different-instance'])
def test_budget_must_bind_the_exact_gateway_ledger_before_any_transport(tmp_path,binding):
    ledger=UsageLedger(tmp_path/'usage.jsonl');seen=[]
    other=UsageLedger(tmp_path/('other.jsonl' if binding=='different-file' else 'usage.jsonl'))
    model=gateway(ledger,lambda req:seen.append(req) or httpx.Response(200,json=payload()))
    if binding=='missing':model._usage_ledger=None
    else:model._usage_budget=UsageBudget(other,max_calls=1)
    with pytest.raises(ProviderResponseError):model.complete(request())
    assert seen==[] and not ledger.path.exists() and not other.path.exists()

def test_reopening_gateway_keeps_failed_request_count_without_product_restart(tmp_path):
    ledger=UsageLedger(tmp_path/'usage.jsonl');seen=[]
    def reply(req):seen.append(req);raise httpx.ReadTimeout('synthetic',request=req)
    with pytest.raises(ProviderResponseError):gateway(ledger,reply).complete(request())
    reopened=UsageLedger(ledger.path)
    with pytest.raises(ProviderResponseError):gateway(reopened,reply).complete(request())
    assert len(seen)==1 and reopened.usage_summary()['entries']==reopened.usage_summary()['unsettled_calls']==1

@pytest.mark.parametrize('case',['consent','domain','mime'])
def test_policy_refusal_has_no_attempt_record_or_transport(tmp_path,case):
    ledger=UsageLedger(tmp_path/'usage.jsonl');seen=[]
    model=gateway(ledger,lambda req:seen.append(req) or httpx.Response(200,json=payload()))
    item=request('vision',allow_cloud=case!='consent',mime_type='application/pdf' if case=='mime' else 'image/png')
    if case=='domain':model.config=ProviderConfig(provider='siliconflow',api_key=KEY,cloud_domains=('admin',))
    with pytest.raises((DataPolicyError,ProviderResponseError)):model.complete(item)
    assert seen==[] and ledger.usage_summary()['entries']==0 and not ledger.path.exists()

@pytest.mark.parametrize('kind',['text','vision','invalid',True])
def test_reservation_kind_is_validated_and_chat_default_remains_text(tmp_path,kind):
    ledger=UsageLedger(tmp_path/'usage.jsonl')
    kwargs=dict(request_hash='a'*64,domain='finance',provider='siliconflow',model='synthetic/model',reserved_tokens=100)
    if kind in ('text','vision'):
        ledger.reserve_attempt(**kwargs,**({} if kind=='text' else dict(kind=kind)))
        assert rows(ledger)[0]['kind']==kind
    else:
        with pytest.raises(UsageLedgerError):ledger.reserve_attempt(**kwargs,kind=kind)
        assert not ledger.path.exists()

def test_concurrent_failed_requests_share_one_durable_admission(tmp_path):
    ledger=UsageLedger(tmp_path/'usage.jsonl');entered=Event();release=Event();seen=[]
    def reply(req):
        seen.append(req);entered.set()
        assert release.wait(5)
        return httpx.Response(503,json={'error':'synthetic'})
    model=gateway(ledger,reply)
    def invoke():
        with pytest.raises(ProviderResponseError):model.complete(request())
    with ThreadPoolExecutor(max_workers=2) as pool:
        first=pool.submit(invoke)
        try:
            assert entered.wait(5);second=pool.submit(invoke)
        finally:release.set()
        first.result(timeout=10);second.result(timeout=10)
    assert len(seen)==1 and ledger.usage_summary()['entries']==1

def test_supported_large_image_uses_configured_reserve_not_base64_character_count(tmp_path):
    ledger=UsageLedger(tmp_path/'usage.jsonl');seen=[]
    def reply(req):
        seen.append((len(req.content),ledger.usage_summary()['budget_tokens']))
        return httpx.Response(200,json=payload())
    result=gateway(ledger,reply,tokens=10000,reserve=4096).complete(request('vision',content=b'x'*(2*1024*1024)))
    assert result.usage==USAGE and len(seen)==1
    assert seen[0][0]>1_000_000 and seen[0][1]==4096
    assert ledger.usage_summary()['entries']==1 and ledger.usage_summary()['total_tokens']==10
