"""Original owner proposal executor must cause payroll writes, not fake SDK evidence."""
import json
import pytest

from tests.test_harness_sessions import controller
from tests.test_harness_step_proposals import ready_turn, draft, approve, execute
from tests.test_finance_account_agent import snapshot
from tests.test_payroll_workflow import ready, start, get, comparison
from tests.test_payroll_preparation import BASE as PAY, upload


def test_owner_draft_approval_and_separate_execution_prepare_native_payroll(controller):
    c, app, root, workers = controller
    row, person = ready(c); flow = start(c, row)
    flow, conversation = ready_turn(controller, 'people', row=flow, step='prepare')
    before = app.state.domains['people_admin'].people.export()
    suggestion = draft(c, conversation, 'people')
    assert app.state.domains['people_admin'].people.export() == before
    execute(c, suggestion, status=409)
    approved = approve(c, suggestion)
    assert approved['approved_by'] == 'admin' and app.state.domains['people_admin'].people.export() == before
    result = execute(c, approved)
    assert result['status'] == 'executed' and result['result']['action_performed']
    native = c.get(PAY + '/' + row['id']).json()
    assert native['data']['status'] == 'prepared' and len(native['data']['cycles']) == 1
    after = app.state.domains['people_admin'].people.export()
    assert execute(c, approved) == result and app.state.domains['people_admin'].people.export() == after
    actual = get(c, flow)['data']['steps']['prepare']['result']['business']
    assert actual['executed_native'] and actual['actor'] == 'admin'


@pytest.mark.parametrize('changed', ['native-version', 'personnel-source'])
def test_approved_stale_candidate_cannot_execute_changed_wages_or_sources(controller, changed):
    c, app, _, _ = controller
    row, person = ready(c); flow = start(c, row)
    flow, conversation = ready_turn(controller, 'people', row=flow, step='prepare')
    approved = approve(c, draft(c, conversation, 'people'))
    if changed == 'native-version': upload(c, row, '测试批准后的资料.txt', b'LATER-NATIVE-INPUT')
    else:
        from tests.test_flows import active
        active(c)
    before = app.state.domains['people_admin'].people.export()
    execute(c, approved, status=409)
    assert app.state.domains['people_admin'].people.export() == before
    assert c.get(PAY + '/' + row['id']).json()['data']['status'] == 'draft'


def test_three_owner_approved_candidates_drive_native_prepare_reconcile_archive(controller):
    c, app, _, _ = controller
    row, person = ready(c); flow = start(c, row)
    for step, state in (('prepare', 'prepared'), ('reconcile', 'reconciled'), ('archive', 'archived')):
        if step == 'reconcile': comparison(c, row, person)
        flow = get(c, flow)
        _, conversation = ready_turn(controller, 'people', row=flow, step=step)
        result = execute(c, approve(c, draft(c, conversation, 'people')))
        assert result['status'] == 'executed'
        assert c.get(PAY + '/' + row['id']).json()['data']['status'] == state
