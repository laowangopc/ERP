"""Wall-clock correction must not rejuvenate or spuriously reject live auth."""
import time

from fastapi import HTTPException
from itsdangerous import URLSafeTimedSerializer
from itsdangerous.timed import TimestampSigner
import pytest
from starlette.requests import Request

from core.auth import Auth

PASSWORD='Synthetic-Clock-Test-2026!'


class SignedFixture:
    # Default object repr intentionally does not expose synthetic cookie/CSRF.
    pass


def request(cookie,csrf='',tool=''):
    headers=[(b'host',b'127.0.0.1'),(b'cookie',('function_lab='+cookie).encode('ascii'))]
    if csrf:headers.append((b'x-csrf-token',csrf.encode('ascii')))
    if tool:headers.append((b'authorization',('Bearer '+tool).encode('ascii')))
    return Request({'type':'http','http_version':'1.1','method':'GET','scheme':'http','path':'/api/session',
                    'root_path':'','query_string':b'','headers':headers,'server':('127.0.0.1',80),'client':('127.0.0.1',12345)})


def make_signed(tmp_path,monkeypatch):
    state=SignedFixture()
    state.wall=[int(time.time())]
    monkeypatch.setattr(TimestampSigner,'get_timestamp',lambda _self:state.wall[0])
    state.auth=Auth(tmp_path/'identity',PASSWORD)
    state.cookie,state.csrf=state.auth.login('admin',PASSWORD,'synthetic-test')
    return state


@pytest.fixture
def signed(tmp_path,monkeypatch):
    return make_signed(tmp_path,monkeypatch)


@pytest.mark.parametrize('seconds',[1,2,60,3600])
def test_issued_session_survives_wall_clock_rollback(signed,seconds):
    signed.wall[0]-=seconds
    assert signed.auth.read(request(signed.cookie))['username']=='admin'


@pytest.mark.parametrize('seconds',[1,2,60,3600])
def test_issued_read_tool_survives_wall_clock_rollback(signed,seconds):
    token=signed.auth.issue_tool(request(signed.cookie,signed.csrf),'legal')
    signed.wall[0]-=seconds
    signed.auth.tool(request(signed.cookie,tool=token),'legal')


def test_forward_expired_session_still_rejected(signed):
    signed.wall[0]+=28801
    with pytest.raises(HTTPException) as caught:signed.auth.read(request(signed.cookie))
    assert caught.value.status_code==401


def test_forward_expired_read_tool_still_rejected(signed):
    token=signed.auth.issue_tool(request(signed.cookie,signed.csrf),'legal')
    signed.wall[0]+=301
    with pytest.raises(HTTPException) as caught:signed.auth.tool(request(signed.cookie,tool=token),'legal')
    assert caught.value.status_code==403


def test_tampered_cookie_still_rejected(signed):
    with pytest.raises(HTTPException) as caught:signed.auth.read(request(signed.cookie+'tampered'))
    assert caught.value.status_code==401


def test_signed_but_unknown_session_still_rejected(signed):
    unknown=signed.auth.signer.dumps({'sid':'not-an-issued-session'},salt='session')
    with pytest.raises(HTTPException) as caught:signed.auth.read(request(unknown))
    assert caught.value.status_code==401


def test_unissued_future_cookie_not_accepted_by_rollback_handling(signed):
    current=signed.wall[0]
    claim=signed.auth.signer.loads(signed.cookie,salt='session')
    signed.wall[0]=current+30
    external=URLSafeTimedSerializer(signed.auth.config['secret'])
    future=external.dumps(claim,salt='session')
    signed.wall[0]=current
    with pytest.raises(HTTPException) as caught:signed.auth.read(request(future))
    assert caught.value.status_code==401


def test_unissued_future_tool_not_accepted_by_rollback_handling(signed):
    signed.auth.read(request(signed.cookie))
    current=signed.wall[0]
    sid=signed.auth.signer.loads(signed.cookie,salt='session')['sid']
    signed.wall[0]=current+30
    external=URLSafeTimedSerializer(signed.auth.config['secret'])
    future=external.dumps({'domain':'legal','sid':sid,'scope':'read-only'},salt='tool')
    signed.wall[0]=current
    with pytest.raises(HTTPException) as caught:signed.auth.tool(request(signed.cookie,tool=future),'legal')
    assert caught.value.status_code==403


def test_revoked_session_not_reinstated_by_rollback(signed):
    token=signed.auth.issue_tool(request(signed.cookie,signed.csrf),'legal')
    signed.auth.sessions.clear()
    signed.wall[0]-=2
    with pytest.raises(HTTPException) as read:signed.auth.read(request(signed.cookie))
    with pytest.raises(HTTPException) as tool:signed.auth.tool(request(signed.cookie,tool=token),'legal')
    assert read.value.status_code==401 and tool.value.status_code==403


def test_wrong_domain_remains_forbidden_after_rollback(signed):
    token=signed.auth.issue_tool(request(signed.cookie,signed.csrf),'legal')
    signed.wall[0]-=2
    with pytest.raises(HTTPException) as caught:signed.auth.tool(request(signed.cookie,tool=token),'finance')
    assert caught.value.status_code==403


def test_wrong_csrf_remains_forbidden_after_rollback(signed):
    signed.wall[0]-=2
    with pytest.raises(HTTPException) as caught:signed.auth.write(request(signed.cookie,'not-the-issued-csrf'))
    assert caught.value.status_code==403


def test_password_rotation_new_session_survives_rollback_old_session_revoked(signed):
    old=signed.cookie
    signed.auth.change_password(PASSWORD,'Synthetic-Clock-Rotated-2026!','synthetic-test')
    cookie,_csrf=signed.auth.login('admin','Synthetic-Clock-Rotated-2026!','synthetic-test')
    signed.wall[0]-=2
    assert signed.auth.read(request(cookie))['username']=='admin'
    with pytest.raises(HTTPException) as caught:signed.auth.read(request(old))
    assert caught.value.status_code==401


@pytest.mark.parametrize('kind,seconds,expected',[('session',28801,401),('tool',301,403)])
def test_monotonic_elapsed_expiry_even_when_wall_clock_is_frozen(tmp_path,monkeypatch,kind,seconds,expected):
    import core.signature_clock as clock_module
    ticks=[100.0]
    monkeypatch.setattr(clock_module,'monotonic',lambda:ticks[0])
    signed=make_signed(tmp_path,monkeypatch)
    token=signed.auth.issue_tool(request(signed.cookie,signed.csrf),'legal') if kind=='tool' else None
    ticks[0]+=seconds
    with pytest.raises(HTTPException) as caught:
        if kind=='session':signed.auth.read(request(signed.cookie))
        else:signed.auth.tool(request(signed.cookie,tool=token),'legal')
    assert caught.value.status_code==expected
