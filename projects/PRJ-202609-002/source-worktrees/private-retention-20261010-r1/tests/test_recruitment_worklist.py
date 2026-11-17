"""Recruitment search/queue projections do not change decisions or expose materials."""
from copy import deepcopy
from datetime import date
import json

from fastapi import HTTPException
import pytest

from core.recruitment_worklist import recruitment_worklist, STAGES
from core.store import Conflict
from tests.test_recruitment import candidate, scheduled, passed, accepted, BASE
from tests.test_flows import cmd, post
from tests.test_finance_account_agent import snapshot

TODAY = date(2026, 9, 14)
QUEUE = '/api/people/recruitment-worklist'


def record(status='applied', code='TEST-A', **changes):
    data = dict(code=code, name='测试候选人甲', role='研发岗位', source_reference='REF-A',
        status=status, applied_on='2026-09-01', review_due='2026-09-12',
        interview_on='2026-09-14', offer_due='2026-09-15', handoff_due='2026-09-16',
        history=[{'note': 'NON-PUBLIC-HISTORY'}], originals=['NON-PUBLIC-ID'],
        material_catalog={'secret': 'PRIVATE-CATALOG'}, salary='PRIVATE-SALARY')
    data.update(changes)
    return {'id': code, 'kind': 'recruitment_candidate', 'version': 2, 'data': data}


@pytest.mark.parametrize('stage,due_on', [('applied','2026-09-12'), ('interviewing','2026-09-14'),
    ('offer_pending','2026-09-15'), ('accepted','2026-09-16'), ('handed_off',None), ('closed',None)])
def test_each_stage_uses_its_native_followup_date(stage, due_on):
    result = recruitment_worklist([record(stage)], TODAY)
    assert result['items'][0]['due_on'] == due_on
    assert result['items'][0]['next_action'] is None if due_on is None else result['items'][0]['next_action']
    assert result['stage_counts'][stage] == 1


@pytest.mark.parametrize('due,count', [('all',6),('overdue',1),('today',1),('upcoming',2),('none',2)])
def test_date_filters_and_counts_do_not_treat_finished_records_as_overdue(due, count):
    result = recruitment_worklist([record(stage, code=str(i)) for i,stage in enumerate(STAGES)], TODAY, due=due)
    assert result['matching_total'] == count
    assert result['due_counts'] == dict(overdue=1, today=1, upcoming=2, none=2)
    assert list(result['stage_counts'].values()) == [1]*6


@pytest.mark.parametrize('q,expected', [('候选人 研发',1),('ref-a',1),('ｔｅｓｔ－ａ',1),
    ('不存在',0),('%',0),("' OR 1=1 --",0),('  研发   REF-A  ',1),('甲 销售',0)])
def test_search_is_casefolded_literal_all_words_in_public_fields(q, expected):
    result = recruitment_worklist([record()], TODAY, q=q)
    assert result['matching_total'] == expected
    assert result['total_candidates'] == 1


def test_only_typed_candidates_and_minimal_metadata_are_returned():
    private = record(code='SECRET-ID')
    private['kind'] = 'employee_private_material'
    result = recruitment_worklist([record(),private], TODAY)
    assert result['total_candidates'] == 1
    assert set(result['items'][0]) == {'id','version','code','name','role','source_reference',
        'status','applied_on','due_on','due_state','next_action'}
    raw = json.dumps(result)
    for secret in ('NON-PUBLIC-HISTORY','NON-PUBLIC-ID','PRIVATE-CATALOG','PRIVATE-SALARY','SECRET-ID'):
        assert secret not in raw
    assert recruitment_worklist([record()], TODAY, q='NON-PUBLIC-HISTORY')['matching_total'] == 0


def test_stage_summary_precedes_stage_filter_and_due_summary_precedes_date_filter():
    result = recruitment_worklist([record(s, str(i)) for i,s in enumerate(STAGES)], TODAY,
        stage='interviewing', due='today')
    assert sum(result['stage_counts'].values()) == 6
    assert result['due_counts'] == dict(overdue=0, today=1, upcoming=0, none=0)
    assert [item['status'] for item in result['items']] == ['interviewing']


@pytest.mark.parametrize('page,expected,count', [(1,1,15),(2,2,15),(3,3,2),(99999,3,2)])
def test_pagination_stays_stable_and_clamps_a_now_empty_last_page(page, expected, count):
    rows = [record(code=f'TEST-{i:02}') for i in range(32)]
    before = deepcopy(rows)
    result = recruitment_worklist(list(reversed(rows)), TODAY, page=page)
    assert result['page'] == expected and result['page_count'] == 3
    assert len(result['items']) == count
    assert [item['code'] for item in result['items']] == [row['data']['code'] for row in rows[(expected-1)*15:expected*15]]
    assert rows == before


def test_pending_missing_stage_date_uses_native_reminder_fallback():
    result = recruitment_worklist([record('accepted', handoff_due=None)], TODAY)
    assert result['items'][0]['due_on'] == '2026-09-12'
    assert result['items'][0]['due_state'] == 'overdue'


def test_empty_result_has_recoverable_first_page():
    result = recruitment_worklist([], TODAY, page=99)
    assert result['page'] == result['page_count'] == 1 and result['items'] == []
    assert result['matching_total'] == result['total_candidates'] == 0


@pytest.mark.parametrize('changes', [{'status':'unknown'}, {'review_due':'2026-9-12'},
    {'review_due':'2026-09-31'}, {'review_due':None}, {'name':None}])
def test_bad_current_facts_fail_closed_instead_of_making_a_false_worklist(changes):
    with pytest.raises(Conflict):
        recruitment_worklist([record(**changes)], TODAY)


@pytest.mark.parametrize('params', [{'stage':'salary'},{'due':'done'},{'page':0},
    {'page_size':51},{'q':'x'*81},{'page':100001}])
def test_http_filter_boundaries_are_rejected(client, params):
    assert client.get(QUEUE, params=params).status_code == 422


def test_login_is_required_and_get_does_not_require_write_confirmation(setup, client):
    anonymous, app, _ = setup
    row = candidate(client)
    anonymous.cookies.clear()
    assert anonymous.get(QUEUE).status_code == 401
    # client/setup share one TestClient; log in again before checking the read-only endpoint.
    from tests.conftest import PASSWORD
    assert client.post('/api/login', json={'username':'admin','password':PASSWORD}).status_code == 200
    client.headers.pop('x-csrf-token', None)
    before = snapshot(app)
    response = client.get(QUEUE)
    assert response.status_code == 200 and response.json()['items'][0]['id'] == row['id']
    assert snapshot(app) == before


def test_api_queue_tracks_human_stage_changes_and_finished_items_stay_readonly(client, setup):
    row = candidate(client)
    assert client.get(QUEUE,params={'due':'overdue'}).json()['matching_total'] == 1
    row = scheduled(client,row)
    row = passed(client,row)
    assert client.get(QUEUE,params={'due':'today'}).json()['items'][0]['status'] == 'offer_pending'
    row = accepted(client,row)
    assert client.get(QUEUE,params={'due':'upcoming'}).json()['items'][0]['status'] == 'accepted'
    row = post(client,BASE+'/'+row['id']+'/handoff',cmd(row,employee_code='TEST-WORKLIST',
        start='2026-09-15',probation_end='2026-10-15',note='测试交接事实',confirmed=True))
    before = snapshot(setup[1])
    result = client.get(QUEUE,params={'due':'none'}).json()
    assert result['items'][0]['id'] == row['id'] and result['items'][0]['status'] == 'handed_off'
    assert client.get(QUEUE,params={'due':'overdue'}).json()['matching_total'] == 0
    assert snapshot(setup[1]) == before
    employee = client.get('/api/people/records').json()[0]
    assert employee['data']['status'] == 'onboarding'


def test_auth_is_rechecked_while_reading_current_queue(client, setup, monkeypatch):
    app = setup[1]
    candidate(client)
    before = snapshot(app)
    auth = app.state.auth
    read, calls = auth.read, []
    def revoke_during_read(request):
        calls.append(1)
        if len(calls) >= 3:
            raise HTTPException(401, '请重新登录后继续。')
        return read(request)
    monkeypatch.setattr(auth,'read',revoke_during_read)
    assert client.get(QUEUE).status_code == 401
    assert len(calls) >= 3 and snapshot(app) == before
