"""Commit rejection preserves all nine real schemas, identities and original rows."""
import json
import os
from pathlib import Path
import sqlite3
from uuid import uuid4

import pytest
from tests.conftest import setup,client,business_stores
from tests.test_reimbursements import BASE,facts,draft,proof
from tests.test_flows import cmd


def eight_database_facts(app):
    stores=business_stores(app).values()
    result=[]
    for store in stores:
        with sqlite3.connect(store.path.as_uri()+'?mode=ro',uri=True) as db:
            schema=db.execute('SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name').fetchall()
            identity=db.execute('SELECT domain FROM identity').fetchall()
        result.append(dict(export=store.export(),schema=schema,identity=identity))
    return result


@pytest.mark.parametrize('kind',['create','change'])
def test_real_written_transaction_rolls_back_records_originals_commands_schema_and_identity(client,setup,monkeypatch,kind):
    app=setup[1];store=app.state.cashbook.store;auth=app.state.auth
    if kind=='create':endpoint,body=BASE,dict(key=str(uuid4()),facts=facts(),synthetic=True)
    else:
        row=proof(client,draft(client))
        endpoint=BASE+'/'+row['id']+'/cancel'
        body=cmd(row,occurred_on='2026-09-14',note='虚构本人核对取消错误费用',evidence_ids=row['data']['originals'],confirmed=True)
    before=eight_database_facts(app);event=store.event;observed=[]
    def written(db,identifier,action,version):
        event(db,identifier,action,version)
        if action==('created' if kind=='create' else 'reimbursement.cancel'):
            actual=store.get(identifier,db)
            assert actual['kind']=='reimbursement' and db.in_transaction
            if kind=='change':assert actual['data']['status']=='cancelled'
            assert db.execute('SELECT COUNT(*) FROM events WHERE object_id=?',(identifier,)).fetchone()[0]>=1
            observed.append(dict(actual_native_record_and_audit_written=True,transaction_active=True))
            with auth.lock:auth.sessions.clear()
    monkeypatch.setattr(store,'event',written)
    denied=client.post(endpoint,json=body)
    after=eight_database_facts(app)
    output=Path(os.environ.get('IDENTITY_OUTPUT',str(setup[2].parent)))/'observations';output.mkdir(exist_ok=True)
    with (output/('schema_atomic_'+kind+'.json')).open('x',encoding='utf-8') as stream:
        json.dump(dict(actual_http=denied.status_code,observations=observed,
            database_count=len(before),all_business_exports_schema_and_identity_equal=before==after,
            original_rows_content_and_fingerprints_part_of_export=True),stream,ensure_ascii=False,indent=2)
    assert observed,'must prove actual native write inside BEGIN, not prepared fixture only'
    assert denied.status_code==401,denied.text
    assert before==after,'preserve all nine database schemas, identities, originals, history, events and commands'
