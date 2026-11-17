"""Synthetic F11 discover/query/page/select/confirm/recheck chain; no bank connection."""
from hashlib import sha256
import json
import os
from pathlib import Path

from tests.conftest import setup, client
from tests.test_flows import cmd, post
from tests.test_cashbook import confirmed
from tests.test_bank_import import BANK, CSV, imported, row, detail, close
from tests.bank_pagination_test_inputs import run_root


def observed(name, values):
    root=run_root()/'observations'
    allowed=run_root()
    assert root.is_absolute() and root.is_relative_to(allowed) and root.name=='observations'
    for part in (root,*root.parents):
        info=part.lstat();assert not part.is_symlink() and not getattr(info,'st_file_attributes',0)&0x400
    with (root/(name+'.json')).open('x',encoding='utf-8',newline='\n') as output:
        json.dump(values,output,ensure_ascii=False,indent=2)
        output.write('\n')


def many_candidates(client, count=51):
    entries=[confirmed(client,reference=f'TEST-PAGE-{number:03d}') for number in range(count)]
    assert all(entry['data']['status']=='confirmed' and entry['data']['confirmation'] for entry in entries)
    batch=imported(client,CSV.replace('BANK-001','TEST-PAGE-STATEMENT'))
    current=row(client,batch)
    # All have the same genuine account/currency/direction/party/date/amount.
    # References differ equally, so the existing tie-break is the native UUID.
    target=sorted(entries,key=lambda entry:entry['id'])[-1]
    return entries,batch,current,target


def test_fifty_first_candidate_can_be_queried_selected_confirmed_and_rechecked(client,setup):
    entries,batch,current,target=many_candidates(client)
    finance=setup[1].state.cashbook
    with finance.lock,finance.store.connect() as db:
        native=[finance.source(finance.entry(entry['id'],db),db) for entry in entries]
    assert len(native)==51 and len(set(native))==51
    before=finance.store.export()
    legacy=client.get(BANK+'/rows/'+current['id']+'/candidates')
    assert legacy.status_code==200 and len(legacy.json())==50
    assert target['id'] not in {item['entry']['id'] for item in legacy.json()}
    endpoint=BANK+'/rows/'+current['id']+'/candidate-page'
    second=client.get(endpoint,params={'offset':50,'limit':50,'query':''})
    new_api=second.status_code!=404
    if new_api:
        assert second.status_code==200,second.text
        candidates=second.json()['items']
    else:
        # Prove the current discovery failure through its actual existing API,
        # not merely by inventing a nonexistent endpoint.
        second=client.get(BANK+'/rows/'+current['id']+'/candidates',
            params={'offset':50,'limit':50,'query':target['data']['facts']['reference']})
        assert second.status_code==200,second.text
        candidates=second.json()
    observed('candidate51-discovery',{'native_confirmed_candidates':51,'native_source_verified':51,
        'legacy_count':len(legacy.json()),'legacy_omits_target':True,'selected_native_target':target['id'],
        'used_new_page_api':new_api,'actual_http':second.status_code,
        'actual_second_page_ids':[item['entry']['id'] for item in candidates],
        'original_CSV_SHA256':sha256(CSV.replace('BANK-001','TEST-PAGE-STATEMENT').encode()).hexdigest(),
        'readonly_whole_store_unchanged':before==finance.store.export()})
    assert target['id'] in {item['entry']['id'] for item in candidates}, (
        'F11_DISCOVERY_GAP: genuine confirmed candidate 51 cannot be discovered by query/page',
        {'native_count':51,'visible_count':len(candidates),'new_page_api':new_api})
    assert new_api, 'Discovery must provide an explicit bounded page and accurate candidate counts.'
    page=second.json()
    assert page['total']==51 and page['offset']==50 and page['limit']==50 and len(page['items'])==1
    assert page['has_previous'] and not page['has_next']
    first=client.get(endpoint,params={'offset':0,'limit':50,'query':''})
    assert first.status_code==200 and len(first.json()['items'])==50 and first.json()['has_next']
    assert first.json()['total']==51
    searched=client.get(endpoint,params={'offset':0,'limit':50,'query':target['data']['facts']['reference']})
    assert searched.status_code==200,searched.text
    assert searched.json()['total']==1 and searched.json()['items'][0]['entry']['id']==target['id']
    assert before==finance.store.export(), 'Querying and pagination must not mutate financial facts.'
    selected=page['items'][0]
    command=cmd(current,note='虚构本人逐项核对分页候选51及银行原CSV',confirmed=True,
        entry_id=selected['entry']['id'],entry_version=selected['entry']['version'],amount='200.00',
        difference_reason='虚构已核对银行编号与内部收付款编号的对应关系',
        selection_token=page['selection_token'])
    endpoint=BANK+'/rows/'+current['id']+'/match-page'
    matched=post(client,endpoint,command)
    assert matched['data']['status']=='matched' and matched['data']['match']['entry_id']==target['id']
    same=post(client,endpoint,command)
    assert same==matched, 'Identical owner-approved request must preserve complete idempotency.'
    closed=close(client,batch)
    checked=detail(client,closed)
    assert checked['closed_current'] and not checked['problems']
    assert checked['totals']['matched']=='200.00' and checked['totals']['pending']=='0.00'
    original=client.get(BANK+'/imports/'+batch['id']+'/original')
    assert original.status_code==200 and original.content==CSV.replace('BANK-001','TEST-PAGE-STATEMENT').encode()
    observed('candidate51-completed',{'entry_id':target['id'],'row_id':current['id'],
        'owner_confirmed_match':matched,'same_request_idempotent':same==matched,
        'batch_closed_current':checked['closed_current'],'totals':checked['totals'],
        'CSV_original_SHA256':sha256(original.content).hexdigest(),'real_bank_connection':False})
