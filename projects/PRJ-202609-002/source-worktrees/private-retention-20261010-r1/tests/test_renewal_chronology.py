"""Committed renewal order, not wall-clock resolution, proves each cycle's steps."""
from datetime import datetime, timedelta, timezone
from copy import deepcopy
from hashlib import sha256
from importlib import import_module
from io import BytesIO
import json
from zipfile import ZipFile, ZIP_DEFLATED

import pytest

from tests.conftest import client, setup
from tests.test_renewals import command, create, original, post
from tests.test_renewal_linked_workflow import completed, cycle, reload
from tests.test_renewal_workflow_archive import download, verify_bytes
from core.store import encoded


@pytest.fixture
def clock(monkeypatch):
    class Clock:
        value = datetime(2026, 9, 14, 12, 0, tzinfo=timezone.utc)

        @classmethod
        def tick(cls, mode):
            if mode == 'backward':
                cls.value -= timedelta(seconds=1)
            elif mode == 'forward':
                cls.value += timedelta(seconds=1)

    class TestDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return Clock.value.astimezone(tz) if tz else Clock.value.replace(tzinfo=None)

    for name in ('people_domain.renewals', 'core.record_evidence', 'core.store'):
        monkeypatch.setattr(import_module(name), 'datetime', TestDateTime)
    return Clock


def ready_cycle(client, clock, mode, row=None):
    row = row or create(client)
    base = '/api/admin/renewals/' + row['id']
    row = post(client, base + '/start', command(row, note='本人开始这一轮合成办理', confirmed=True))
    clock.tick(mode)
    row, material = original(client, row, '准备-' + row['id'] + '-' + str(row['data']['period_no']) + '.txt')
    clock.tick(mode)
    row = post(client, base + '/materials', command(row, evidence_ids=[material],
        note='本人核对本轮新上传资料', confirmed=True))
    return row, material


def close_cycle(client, clock, mode, *, row=None, branch='renew', later=False):
    row, material = ready_cycle(client, clock, mode, row)
    base = '/api/admin/renewals/' + row['id']
    clock.tick(mode)
    row = post(client, base + '/decision', command(row, decision=branch,
        reason='本人明确选择这一轮办理结果', confirmed=True))
    clock.tick(mode)
    row, result = original(client, row, '独立结果-' + row['id'] + '-' + str(row['data']['period_no']) + '.txt')
    clock.tick(mode)
    values = dict(evidence_ids=[result], result_reference='SYNTHETIC-ORDER-RESULT',
        note='本人登记独立实际结果', confirmed=True)
    if branch == 'renew':
        values.update(new_from='2027-10-01' if later else '2026-10-01',
            new_until='2028-09-30' if later else '2027-09-30', fee='1300.00')
    else:
        values.update(stopped_on='2026-09-14')
    row = post(client, base + ('/renewed' if branch == 'renew' else '/stopped'), command(row, **values))
    return row, material, result


@pytest.mark.parametrize('mode', ['equal', 'backward'])
@pytest.mark.parametrize('branch', ['renew', 'stop'])
def test_same_or_backward_clock_native_sop_and_independent_archive(client, setup, clock, tmp_path, mode, branch):
    native, material, result = close_cycle(client, clock, mode, branch=branch)
    native, row = completed(client, native=native)
    store = setup[1].state.domains['people_admin'].admin
    before = store.export()
    raw = download(client, row).content
    assert verify_bytes(raw, tmp_path)['result'] == 'PASS'
    assert store.export() == before
    with ZipFile(BytesIO(raw)) as package:
        prefix = 'renewal-cycles/' + native['id'] + '/' + cycle(native) + '/'
        source = json.loads(package.read(prefix + 'record.json'))
        audit = json.loads(package.read(prefix + 'audit.json'))
    assert source['schema'] == 2
    order = source['chronology']
    assert order['owner_id'] == native['id'] and order['cycle_id'] == cycle(native)
    stages = order['stages']
    assert stages['start']['seq'] < stages['materials']['seq'] < stages['decision']['seq'] < stages['result']['seq']
    assert stages['start']['seq'] < order['originals'][material]['created_seq'] < stages['materials']['seq']
    assert stages['decision']['seq'] < order['originals'][result]['created_seq'] < stages['result']['seq']
    assert all(frame['seq'] in {event['seq'] for event in audit['events']} for frame in stages.values())
    assert reload(client, row)['business_check']['closed_current'] is True


@pytest.mark.parametrize('mode', ['equal', 'backward'])
def test_old_cycle_material_reuse_remains_atomic_rejection(client, setup, clock, mode):
    native, old_material, _ = close_cycle(client, clock, mode)
    base = '/api/admin/renewals/' + native['id']
    clock.tick(mode)
    native = post(client, base + '/start', command(native, note='本人开始第二轮', confirmed=True))
    store = setup[1].state.domains['people_admin'].admin
    before = store.export()
    post(client, base + '/materials', command(native, evidence_ids=[old_material],
        note='旧周期材料不能直接复用', confirmed=True), 409)
    assert store.export() == before


@pytest.mark.parametrize('mode', ['equal', 'backward'])
def test_predecision_original_cannot_be_current_result(client, setup, clock, mode):
    native, _ = ready_cycle(client, clock, mode)
    base = '/api/admin/renewals/' + native['id']
    clock.tick(mode)
    native, early = original(client, native, '本人决定前上传的独立字节.txt')
    clock.tick(mode)
    native = post(client, base + '/decision', command(native, decision='renew',
        reason='本人此时才作出决定', confirmed=True))
    store = setup[1].state.domains['people_admin'].admin
    before = store.export()
    post(client, base + '/renewed', command(native, new_from='2026-10-01', new_until='2027-09-30',
        fee='1300.00', evidence_ids=[early], result_reference='EARLY-NOT-RESULT',
        note='决定前原件不作为结果', confirmed=True), 409)
    assert store.export() == before


@pytest.mark.parametrize('mode', ['equal', 'backward'])
def test_wrong_owner_original_is_rejected_before_chronology(client, setup, clock, mode):
    first = create(client)
    second = create(client, code='TEST-ORDER-OTHER')
    for row in (first, second):
        changed = post(client, '/api/admin/renewals/' + row['id'] + '/start',
            command(row, note='本人分别开始两份台账', confirmed=True))
        if row['id'] == first['id']:
            first = changed
        else:
            second = changed
    clock.tick(mode)
    second, wrong = original(client, second, '另一份台账的原件.txt')
    store = setup[1].state.domains['people_admin'].admin
    before = store.export()
    post(client, '/api/admin/renewals/' + first['id'] + '/materials',
        command(first, evidence_ids=[wrong], note='不能使用另一份原件', confirmed=True), 404)
    assert store.export() == before


@pytest.mark.parametrize('damage', ['missing_start_event', 'missing_original_event', 'bad_start_digest',
    'missing_stage_command', 'mismatched_stage_reply', 'reordered_original_event'])
def test_missing_or_corrupt_committed_order_is_fail_closed(client, setup, clock, damage):
    native = create(client)
    base = '/api/admin/renewals/' + native['id']
    native = post(client, base + '/start', command(native, note='本人开始新的合成周期', confirmed=True))
    clock.tick('forward')
    native, material = original(client, native, '有效时间后上传的准备资料.txt')
    store = setup[1].state.domains['people_admin'].admin
    with store.connect() as db:
        if damage == 'missing_start_event':
            db.execute("DELETE FROM events WHERE object_id=? AND action='renewal.start'", (native['id'],))
        elif damage == 'missing_original_event':
            db.execute('DELETE FROM events WHERE object_id=?', (material,))
        elif damage == 'bad_start_digest':
            db.execute("UPDATE events SET digest=? WHERE object_id=? AND action='renewal.start'", ('0' * 64, native['id']))
        elif damage in {'missing_stage_command', 'mismatched_stage_reply'}:
            entry = db.execute("SELECT key,result FROM commands WHERE json_extract(result,'$.id')=? AND json_extract(result,'$.version')=2", (native['id'],)).fetchone()
            assert entry
            if damage == 'missing_stage_command':
                db.execute('DELETE FROM commands WHERE key=?', (entry['key'],))
            else:
                value = json.loads(entry['result'])
                value['data']['pending']['id'] = '00000000-0000-4000-8000-000000000000'
                db.execute('UPDATE commands SET result=? WHERE key=?', (json.dumps(value), entry['key']))
        else:
            db.execute('UPDATE events SET seq=100 WHERE object_id=?', (material,))
    before = store.export()
    post(client, base + '/materials', command(native, evidence_ids=[material],
        note='无法证明的顺序不得确认', confirmed=True), 409)
    assert store.export() == before


def rewrite_cycle_package(raw, transform):
    with ZipFile(BytesIO(raw)) as package:
        files = {name: package.read(name) for name in package.namelist()}
    manifest = json.loads(files.pop('manifest.json'))
    prefix = 'renewal-cycles/' + manifest['business']['id'] + '/' + manifest['business']['cycle_id'] + '/'
    source = json.loads(files[prefix + 'record.json'])
    metadata = json.loads(files[prefix + 'originals.json'])
    audit = json.loads(files[prefix + 'audit.json'])
    envelope = json.loads(files['workflow/record.json'])
    transform(source, metadata, audit)
    envelope['payload']['business_snapshot']['snapshot']['cycle'] = deepcopy(source)
    envelope['payload']['business_snapshot']['snapshot']['originals'] = [
        deepcopy(item['metadata']) for item in metadata['originals']]
    envelope['sha256'] = sha256(encoded(envelope['payload']).encode()).hexdigest()
    for name, value in [('record.json', source), ('originals.json', metadata), ('audit.json', audit)]:
        files[prefix + name] = encoded(value).encode()
    files['workflow/record.json'] = encoded(envelope).encode()
    manifest['files'] = {name: {**manifest['files'].get(name, {}), 'size': len(value),
        'sha256': sha256(value).hexdigest()} for name, value in files.items()}
    output = BytesIO()
    with ZipFile(output, 'w', compression=ZIP_DEFLATED) as package:
        for name, value in files.items():
            package.writestr(name, value)
        package.writestr('manifest.json', encoded(manifest).encode())
    return output.getvalue()


@pytest.mark.parametrize('mode', ['equal', 'backward'])
def test_next_cycle_does_not_change_old_order_receipts_or_leak_cycle_history(client, clock, tmp_path, mode):
    native, _, _ = close_cycle(client, clock, mode)
    native, row = completed(client, native=native)
    saved = deepcopy(row['data']['steps'])
    old_cycle = cycle(native)
    native, _, _ = close_cycle(client, clock, mode, row=native, later=True)
    assert cycle(native) != old_cycle
    refreshed = reload(client, row)
    assert refreshed['data']['steps'] == saved
    assert refreshed['business_check']['closed_current'] is True
    raw = download(client, row).content
    assert verify_bytes(raw, tmp_path)['result'] == 'PASS'
    with ZipFile(BytesIO(raw)) as package:
        source = json.loads(package.read('renewal-cycles/' + native['id'] + '/' + old_cycle + '/record.json'))
    assert source['cycle_id'] == old_cycle
    assert len(source['history']) == 4
    assert source['history'][-1] == native['data']['periods'][0]['renewal']['result']
    assert source['history'][-1] != native['data']['periods'][1]['renewal']['result']


@pytest.mark.parametrize('damage', ['missing_order', 'wrong_cycle', 'reordered_stage', 'bad_fact',
    'boolean_version', 'missing_original_audit', 'bad_audit_digest', 'reordered_audit', 'changed_original_time'])
def test_rehashed_archive_cannot_forge_committed_order(client, clock, tmp_path, damage):
    native, _, result = close_cycle(client, clock, 'equal')
    _, row = completed(client, native=native)
    raw = download(client, row).content

    def damage_package(source, metadata, audit):
        order = source['chronology']
        if damage == 'missing_order':
            source.pop('chronology')
        elif damage == 'wrong_cycle':
            order['cycle_id'] = '00000000-0000-4000-8000-000000000000'
        elif damage == 'reordered_stage':
            order['stages']['decision']['seq'] = order['stages']['start']['seq']
        elif damage == 'bad_fact':
            order['stages']['result']['fact_sha256'] = '0' * 64
        elif damage == 'boolean_version':
            order['originals'][result]['owner_version'] = True
        elif damage == 'missing_original_audit':
            audit['events'] = [event for event in audit['events'] if event['object_id'] != result]
        elif damage == 'bad_audit_digest':
            audit['events'][0]['digest'] = '0' * 64
        elif damage == 'reordered_audit':
            audit['events'].reverse()
        else:
            metadata['originals'][0]['metadata']['at'] = '2027-10-01T00:00:00+00:00'

    with pytest.raises(ValueError):
        verify_bytes(rewrite_cycle_package(raw, damage_package), tmp_path, 'forged-order.zip')


@pytest.mark.parametrize('mode', ['forward', 'equal'])
def test_synthetic_legacy_format_keeps_strict_timestamp_validation(client, clock, tmp_path, mode):
    native, _, _ = close_cycle(client, clock, mode)
    _, row = completed(client, native=native)
    raw = download(client, row).content

    def legacy(source, metadata, audit):
        source['schema'] = 1
        source.pop('chronology')

    old_format = rewrite_cycle_package(raw, legacy)
    if mode == 'forward':
        assert verify_bytes(old_format, tmp_path, 'synthetic-legacy.zip')['result'] == 'PASS'
    else:
        with pytest.raises(ValueError):
            verify_bytes(old_format, tmp_path, 'invalid-legacy-equal-clock.zip')


@pytest.mark.parametrize('damage', ['naive_start', 'boolean_period'])
def test_invalid_persisted_cycle_shape_is_fail_closed(client, setup, clock, damage):
    native = create(client)
    base = '/api/admin/renewals/' + native['id']
    native = post(client, base + '/start', command(native, note='本人开始形状核查', confirmed=True))
    clock.tick('forward')
    native, material = original(client, native, '正常顺序的合成原件.txt')
    store = setup[1].state.domains['people_admin'].admin
    with store.connect() as db:
        value = json.loads(db.execute('SELECT data FROM records WHERE id=?', (native['id'],)).fetchone()['data'])
        if damage == 'boolean_period':
            value['period_no'] = True
        else:
            value['pending']['started_at'] = '2026-09-14T12:00:00'
            entry = db.execute("SELECT key,result FROM commands WHERE json_extract(result,'$.id')=? AND json_extract(result,'$.version')=2", (native['id'],)).fetchone()
            reply = json.loads(entry['result'])
            reply['data']['pending']['started_at'] = value['pending']['started_at']
            db.execute('UPDATE commands SET result=? WHERE key=?', (encoded(reply), entry['key']))
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(value), native['id']))
    before = store.export()
    post(client, base + '/materials', command(native, evidence_ids=[material],
        note='损坏周期形状不能确认', confirmed=True), 409)
    assert store.export() == before
