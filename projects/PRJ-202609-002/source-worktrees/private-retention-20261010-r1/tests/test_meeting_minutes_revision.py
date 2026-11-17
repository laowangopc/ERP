"""D-only meeting amendments must retain evidence and renew decision context."""
from copy import deepcopy
from uuid import uuid4

import pytest

from core.store import encoded
from tests.test_meetings import meeting, command
from tests.test_meeting_evidence import (
    post, put_file, confirmed, progressed, accepted, mutate,
)


def revise(client, row, *, expected=200, refs=None, text='更正后的测试纪要：逐项重新核对', **extra):
    return post(client, '/api/admin/meetings/' + row['id'] + '/minutes/revise',
        command(row, minutes=text, note='保留原纪要并说明此次更正',
                originals=refs if refs is not None else [row['data']['originals'][-1]],
                confirmed=True, **extra), expected=expected)


def test_minutes_revision_keeps_old_minutes_and_requires_new_round_result(setup, client):
    client, app, _ = setup
    row, decision_id = progressed(client, confirmed(client))
    original_minutes = deepcopy(row['data']['minutes'])
    original_progress = deepcopy(row['data']['decisions'][0]['progress'])
    row = put_file(client, row, b'fictional amended minutes version 2')
    row = revise(client, row)
    assert row['data']['minutes_history'] == [original_minutes, row['data']['minutes']]
    assert row['data']['minutes']['revision'] == 2
    decision = row['data']['decisions'][0]
    assert decision['evidence_round'] == 2 and decision['minutes_revision'] == 2
    assert decision['progress'] == original_progress
    path = '/api/admin/meetings/' + row['id'] + '/decisions/' + decision_id
    row = put_file(client, row, b'fictional amended result')
    before = app.state.domains['people_admin'].admin.export()
    post(client, path + '/accept', command(row, result='不能借更正前进展验收',
        evidence_reference='此次实际结果', originals=[row['data']['originals'][-1]], confirmed=True), expected=409)
    assert app.state.domains['people_admin'].admin.export() == before
    row = post(client, path + '/progress', command(row, update='按照第二版纪要重新核对', confirmed=True))
    row = post(client, path + '/accept', command(row, result='第二版纪要对应结果已核对',
        evidence_reference='本轮结果原件', originals=[row['data']['originals'][-1]], confirmed=True))
    receipt = row['data']['decisions'][0]['accepted']
    assert receipt['minutes_revision'] == 2 and receipt['evidence_round'] == 2
    row = post(client, '/api/admin/meetings/' + row['id'] + '/archive',
               command(row, note='两版纪要和本轮结果均保留', confirmed=True))
    assert row['data']['status'] == 'archived'


def test_amendment_cannot_silently_revoke_accepted_decision_and_preserves_history(setup, client):
    client, app, _ = setup
    row, decision_id = accepted(client)
    previous = deepcopy(row['data']['decisions'][0]['accepted'])
    row = put_file(client, row, b'fictional new minutes after acceptance')
    before = app.state.domains['people_admin'].admin.export()
    revise(client, row, expected=409)
    assert app.state.domains['people_admin'].admin.export() == before
    path = '/api/admin/meetings/' + row['id'] + '/decisions/' + decision_id
    row = post(client, path + '/reopen', command(row, reason='纪要有更正需明确重新核对', confirmed=True))
    row = revise(client, row)
    assert previous in row['data']['decisions'][0]['history']
    assert row['data']['decisions'][0]['accepted'] is None
    assert len(row['data']['minutes_history']) == 2


@pytest.mark.parametrize('source', ['missing', 'same-id', 'same-bytes', 'foreign', 'result'])
def test_amendment_requires_its_own_new_actual_minutes_original_readonly(setup, client, source):
    client, app, _ = setup
    row, decision_id = progressed(client, confirmed(client))
    refs = [] if source == 'missing' else [row['data']['originals'][0]]
    if source == 'same-bytes':
        row = put_file(client, row)
        refs = [row['data']['originals'][-1]]
    if source == 'foreign':
        other = put_file(client, meeting(client, code='TEST-FOREIGN-' + uuid4().hex[:6]), b'other minutes')
        refs = other['data']['originals']
    if source == 'result':
        row = put_file(client, row, b'fictional previous result')
        path = '/api/admin/meetings/' + row['id'] + '/decisions/' + decision_id
        row = post(client, path + '/accept', command(row, result='首轮结果已核对',
            evidence_reference='首轮原件', originals=[row['data']['originals'][-1]], confirmed=True))
        row = post(client, path + '/reopen', command(row, reason='更正纪要重新核对', confirmed=True))
        refs = [row['data']['originals'][-1]]
    before = app.state.domains['people_admin'].admin.export()
    revise(client, row, expected=409, refs=refs)
    assert app.state.domains['people_admin'].admin.export() == before


def test_amendment_idempotency_stale_version_and_same_text_guards(setup, client):
    client, app, _ = setup
    stale = confirmed(client)
    row = put_file(client, stale, b'fictional revised minutes for retry')
    store = app.state.domains['people_admin'].admin
    before = store.export()
    revise(client, stale, expected=409, refs=[row['data']['originals'][-1]])
    revise(client, row, expected=409, text=row['data']['minutes']['text'])
    assert store.export() == before
    body = command(row, minutes='已说明更正事项的第二版测试纪要',
        note='明确更正原因且保留前版', originals=[row['data']['originals'][-1]], confirmed=True)
    path = '/api/admin/meetings/' + row['id'] + '/minutes/revise'
    changed = post(client, path, body)
    assert post(client, path, body) == changed
    body['minutes'] = '不能用同一命令编号换成第三版'
    before = store.export()
    post(client, path, body, expected=409)
    assert store.export() == before


@pytest.mark.parametrize('target', ['old-original', 'old-text', 'current-history', 'accepted-context'])
def test_archive_rechecks_each_minutes_revision_and_decision_context(setup, client, target):
    client, app, _ = setup
    row, decision_id = progressed(client, confirmed(client))
    old_ref = row['data']['originals'][0]
    row = put_file(client, row, b'fictional revised minutes for archive')
    row = revise(client, row)
    path = '/api/admin/meetings/' + row['id'] + '/decisions/' + decision_id
    row = post(client, path + '/progress', command(row, update='已按新版纪要核对结果', confirmed=True))
    row = put_file(client, row, b'fictional actual result after amendment')
    row = post(client, path + '/accept', command(row, result='新版结果核对符合测试标准',
        evidence_reference='新版结果实际原件', originals=[row['data']['originals'][-1]], confirmed=True))
    store = app.state.domains['people_admin'].admin
    if target == 'old-original':
        mutate(store, old_ref, lambda data: data.update(sha256='0' * 64))
    else:
        def change(data):
            if target == 'old-text':
                data['minutes_history'][0]['text'] = '静默改写第一版纪要'
            elif target == 'current-history':
                data['minutes_history'][-1]['note'] = '不同于当前纪要'
            else:
                data['decisions'][0]['accepted']['minutes_revision'] = 1
                data['decisions'][0]['history'][-1]['minutes_revision'] = 1
        mutate(store, row['id'], change)
    before = store.export()
    post(client, '/api/admin/meetings/' + row['id'] + '/archive',
        command(row, note='任何历史差异不能静默忽略', confirmed=True), expected=409)
    assert store.export() == before


def test_archived_and_legacy_minutes_cannot_be_silently_amended(setup, client):
    client, app, _ = setup
    row, _ = accepted(client)
    row = post(client, '/api/admin/meetings/' + row['id'] + '/archive',
        command(row, note='已实际归档不得直接覆盖', confirmed=True))
    before = app.state.domains['people_admin'].admin.export()
    revise(client, row, expected=409)
    assert app.state.domains['people_admin'].admin.export() == before
    legacy = deepcopy(row['data'])
    legacy.pop('meeting_evidence_schema')
    legacy.update(status='confirmed', code='TEST-TEXT-LEGACY')
    old = app.state.domains['people_admin'].admin.create('meeting', legacy, str(uuid4()))
    before = app.state.domains['people_admin'].admin.export()
    revise(client, old, expected=409)
    assert app.state.domains['people_admin'].admin.export() == before

