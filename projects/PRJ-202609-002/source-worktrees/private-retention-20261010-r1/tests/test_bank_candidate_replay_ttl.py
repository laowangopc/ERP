"""Previously committed owner request stays idempotent after its page proof expires."""
from copy import deepcopy
from uuid import uuid4
from itsdangerous.timed import TimestampSigner
from tests.conftest import setup,client
from tests.test_flows import post
from tests.test_bank_candidate_page_guards import prepared,endpoint,no_write
from tests.test_bank_candidate_pagination import observed

def test_completed_exact_request_replay_survives_page_ttl_without_new_write(client,setup,monkeypatch):
    _,current,_,_,body=prepared(client)
    first=post(client,endpoint(current),body)
    before=no_write(setup[1])
    native=TimestampSigner.get_timestamp
    monkeypatch.setattr(TimestampSigner,'get_timestamp',lambda self:native(self)+301)
    replay=client.post(endpoint(current),json=body)
    observed('expired_completed_replay',{'actual_http':replay.status_code,'first_committed_result':first,
      'elapsed_native_signature_seconds':301,'same_key_body':True,'eight_exports_unchanged':before==no_write(setup[1])})
    assert replay.status_code==200,('completed exact request must return original result after page TTL, not rematch',replay.text)
    assert replay.json()==first and before==no_write(setup[1])
    new_key=client.post(endpoint(current),json={**body,'key':str(uuid4())})
    assert new_key.status_code==409 and before==no_write(setup[1])
    altered=client.post(endpoint(current),json={**body,'note':'改变已经成功的本人办理意见'})
    assert altered.status_code==409 and before==no_write(setup[1])
