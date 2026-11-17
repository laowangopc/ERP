"""Real TestClient threads/SQLite/native originals; detect a wait ring safely."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
from threading import Event,Thread,get_ident
from urllib.parse import quote
from uuid import uuid4

import pytest
from tests.conftest import setup,client
from tests.test_reimbursements import BASE,draft,facts
from tests.test_bank_candidate_page_guards import prepared,endpoint as bank_endpoint


class WaitRingDetected(RuntimeError):pass


@pytest.mark.parametrize('domain',['reimbursement','bank-page'])
def test_native_original_upload_and_money_write_finish_without_auth_domain_wait_ring(client,setup,monkeypatch,domain):
    app=setup[1];auth=app.state.auth;finance=app.state.cashbook
    upload_owner=draft(client);files=finance.reimbursements.files
    if domain=='reimbursement':endpoint,body=BASE,dict(key=str(uuid4()),facts=facts(),synthetic=True)
    else:
        _batch,current,_cash,_page,body=prepared(client)
        endpoint=bank_endpoint(current)
    acquired=Event();upload_owns_auth=Event();cycles=[];responses=[];errors=[];transaction_thread=[];armed=[True]
    connect=finance.store.connect;upload=files.upload;write=auth.write
    @contextmanager
    def connected():
        with connect() as db:
            if armed[0]:
                armed[0]=False;transaction_thread.append(get_ident());assert db.in_transaction
                acquired.set()
                # If the new scope already owns auth AFTER BEGIN, the uploader
                # cannot enter that lock until commit; do not wait for it here.
                if not auth.lock._is_owned():
                    assert upload_owns_auth.wait(5),'must reach real original upload holding auth before its domain wait'
            yield db
    def uploading(*args,**kwargs):
        assert auth.lock._is_owned(),'real RecordEvidence upload_authorized must own native auth lock'
        upload_owns_auth.set()
        return upload(*args,**kwargs)
    def checked(request):
        if (transaction_thread and get_ident()==transaction_thread[0] and request.url.path==endpoint
                and upload_owns_auth.is_set() and not auth.lock._is_owned()):
            if not auth.lock.acquire(blocking=False):
                cycles.append(dict(real_domain_and_SQL_transaction_held=True,
                    real_original_upload_holds_auth_and_waits_same_domain=True,
                    guard_would_wait_auth=True,safely_aborted_before_blocking=True))
                # Rollback releases domain so the actual upload finishes. No
                # permanently blocked native thread is created by this probe.
                raise WaitRingDetected('real auth/domain wait ring detected and safely released')
            auth.lock.release()
        return write(request)
    monkeypatch.setattr(finance.store,'connect',connected)
    monkeypatch.setattr(files,'upload',uploading)
    monkeypatch.setattr(auth,'write',checked)
    def money():
        try:responses.append(('money',client.post(endpoint,json=body)))
        except BaseException as error:errors.append(('money',type(error).__name__,str(error)))
    def original():
        try:
            response=client.post(BASE+'/'+upload_owner['id']+'/originals',content=b'Fictional concurrent original',headers={
                'content-type':'application/octet-stream','x-command-key':str(uuid4()),
                'x-record-version':str(upload_owner['version']),'x-file-name':quote('虚构并发依据.txt'),
                'x-change-reason':quote('虚构本人补充费用原件')})
            responses.append(('original',response))
        except BaseException as error:errors.append(('original',type(error).__name__,str(error)))
    money_thread=Thread(target=money);original_thread=Thread(target=original)
    money_thread.start()
    started=acquired.wait(5)
    if started:original_thread.start()
    money_thread.join(10)
    if started:original_thread.join(10)
    ended=not money_thread.is_alive() and (not started or not original_thread.is_alive())
    output=Path(os.environ.get('IDENTITY_OUTPUT',str(setup[2].parent)))/'observations';output.mkdir(exist_ok=True)
    with (output/('lock_order_'+domain+'.json')).open('x',encoding='utf-8') as stream:
        json.dump(dict(transaction_started=started,cycle_observations=cycles,threads_ended=ended,
            actual_responses=[dict(operation=operation,status=response.status_code) for operation,response in responses],
            actual_errors=errors,no_real_materials_or_service=True),stream,ensure_ascii=False,indent=2)
    assert started and ended,'all real synthetic request threads must finish, never leak a deadlock'
    assert not cycles and not errors,'real native originals/auth/domain wait ring must not exist'
    assert len(responses)==2 and all(response.status_code==200 for _,response in responses)
