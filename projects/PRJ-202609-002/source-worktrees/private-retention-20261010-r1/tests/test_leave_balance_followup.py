"""Real domain reminders and bounded people review; fictional materials only."""
from tests.test_flows import active, cmd, key, post
from tests.test_leave_balances import BASE, approved, account, bind, evidence, inspect, leave, reconcile
from tests.test_private_people_materials import RAW, unlock, upload


def reminders(client):
    result = client.post('/api/reminders/people/refresh')
    assert result.status_code == 200, result.text
    return [row for row in result.json() if row['data']['source_type']=='leave_balance']


def test_draft_reminder_and_tool_review_do_not_publish_private_originals(client, setup):
    person = active(client); row = account(client, person)
    unlock(client, person); upload(client, person)
    items = reminders(client)
    assert any(item['data']['case_id']==row['id'] and item['data']['step']=='approve' and item['data']['status']=='open' for item in items)
    response = client.get('/api/people/checks')
    assert response.status_code == 200 and any(item.get('source')=='leave_balance' and item['id']==row['id'] for item in response.json())
    assert RAW.decode() not in response.text and '虚构私密资料.txt' not in response.text
    token = client.post('/api/tools/token/people').json()['token']
    before = setup[1].state.domains['people_admin'].people.export()
    response = client.post('/api/people/tools/run', json={'name':'people.review_checks','arguments':{}}, headers={'authorization':'Bearer '+token})
    assert response.status_code == 200, response.text
    assert any(item.get('source')=='leave_balance' and item['id']==row['id'] for item in response.json()['items'])
    assert RAW.decode() not in response.text and '虚构私密资料.txt' not in response.text
    assert setup[1].state.domains['people_admin'].people.export() == before


def test_mark_read_never_reconciles_and_unchanged_refresh_is_exact(client, setup):
    row = approved(client, active(client))
    reminder = next(item for item in reminders(client) if item['data']['step']=='reconcile')
    before = setup[1].state.domains['people_admin'].leave_balances.get(row['id'])
    result = client.post('/api/reminders/people/'+reminder['id']+'/action?source=leave_balance', json=cmd(reminder,action='read',note='',until=None))
    assert result.status_code == 200, result.text
    assert result.json()['data']['status']=='open' and not result.json()['data']['unread']
    assert setup[1].state.domains['people_admin'].leave_balances.get(row['id']) == before
    exported = setup[1].state.domains['people_admin'].people.export()
    reminders(client)
    assert setup[1].state.domains['people_admin'].people.export() == exported


def test_new_source_reopens_reconciliation_reminder_without_changing_allowance(client):
    person = active(client); row = approved(client, person); row = reconcile(client,row)
    reminders(client)
    source = leave(client,person)
    items = reminders(client)
    assert any(item['data']['step']=='reconcile' and item['data']['status']=='open' and item['data']['unread'] for item in items)
    assert inspect(client,row)['balance']['available_days'] is None
    assert client.get(BASE+'/'+row['id']).json()==row
    row = bind(client,row,source); row = reconcile(client,row)
    assert not any(item['data']['step']=='reconcile' and item['data']['status']=='open' for item in reminders(client))


def test_closed_review_becomes_pending_when_new_source_arrives(client):
    person = active(client); row = approved(client,person); row = reconcile(client,row)
    row = post(client,BASE+'/'+row['id']+'/close',evidence(row,fingerprint=inspect(client,row)['fingerprint']))
    assert not any(item['data']['status']=='open' for item in reminders(client))
    leave(client,person)
    assert any(item['data']['step']=='reconcile' and item['data']['status']=='open' for item in reminders(client))
    current = client.get(BASE+'/'+row['id']).json()
    assert current['data']['status']=='closed' and current['data']['close_review']==row['data']['close_review']


def test_wrong_domain_cannot_action_people_allowance_reminder(client,setup):
    row = approved(client,active(client)); reminder = next(item for item in reminders(client) if item['data']['step']=='reconcile')
    before = setup[1].state.domains['people_admin'].people.export()
    response = client.post('/api/reminders/admin/'+reminder['id']+'/action?source=leave_balance',json=cmd(reminder,action='read',note='',until=None))
    assert response.status_code in {404,422}, response.text
    assert setup[1].state.domains['people_admin'].people.export()==before
