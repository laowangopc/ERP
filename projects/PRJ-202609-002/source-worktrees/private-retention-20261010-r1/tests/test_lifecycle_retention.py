"""Genuine synthetic B-08 capture, immutable historical reads and ownership gates."""
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile

import pytest
from core.store import encoded
from tests.test_people_lifecycle_sop import BASE, STEPS, do, native, start
from tests.test_flows import cmd, post
from tests.test_workflows import case


def endpoint(flow):
    return BASE + '/cases/' + flow['id'] + '/lifecycle-history'


def history(client, flow):
    response = client.get(endpoint(flow))
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['historical_only'] is True and result['current_native_validated'] is False
    assert result['professional_approval_verified'] is False and result['source_authenticity_verified'] is False
    return result


@pytest.mark.parametrize('kind', ('probation', 'assignment', 'labor'))
def test_capture_four_observations_and_originals_without_native_writes(client, setup, kind):
    employee, selected = native(client, kind)
    services = setup[1].state.domains
    before = {name: service.export() for name, service in
        [('people', services['people_admin'].people), ('legal', services['legal'].store)]}
    flow = start(client, kind, selected)
    for key in STEPS:
        flow = do(client, flow, step=key)
        proof = flow['data']['steps'][key]['result']['business']
        assert proof['retained_snapshot']['case_id'] == flow['id']
        assert proof['retained_snapshot']['step'] == key
    saved = history(client, flow)
    assert len(saved['observations']) == len(saved['confirmations']) == 4
    assert not saved['missing_retention']
    assert {row['data']['step'] for row in saved['observations']} == set(STEPS)
    assert len(saved['originals']) == (2 if kind == 'labor' else 1), 'Four steps must reuse identical retained originals'
    for ref in saved['originals']:
        response = client.get(endpoint(flow) + '/originals/' + ref['id'])
        assert response.status_code == 200, response.text
        assert len(response.content) == ref['size']
        assert sha256(response.content).hexdigest() == ref['sha256'] == response.headers['X-Content-SHA256']
    response = client.get(endpoint(flow) + '/archive')
    assert response.status_code == 200, response.text
    packet = Path(os.environ['LIFECYCLE_EVIDENCE']) / ('history-' + kind + '.zip')
    packet.write_bytes(response.content)
    from core import people_lifecycle_history_verify as trusted
    verifier = Path(trusted.__file__)
    checked = subprocess.run([sys.executable, '-I', '-S', '-B', str(verifier), str(packet)], capture_output=True,
        text=True, encoding='utf-8', timeout=30)
    evidence = dict(actual_exit=checked.returncode, stdout=checked.stdout, stderr=checked.stderr,
        archive_sha256=sha256(response.content).hexdigest(), verifier_sha256=sha256(verifier.read_bytes()).hexdigest(), never_execute_zip_code=True)
    (packet.parent / ('history-' + kind + '-trusted.json')).write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding='utf-8')
    assert checked.returncode == 0, (checked.stdout, checked.stderr)
    assert before == {name: service.export() for name, service in
        [('people', services['people_admin'].people), ('legal', services['legal'].store)]}


@pytest.mark.parametrize('kind', ('probation', 'assignment', 'labor'))
def test_historical_original_survives_corrupt_current_native_source(client, setup, kind):
    employee, selected = native(client, kind)
    flow = start(client, kind, selected)
    for key in STEPS: flow = do(client, flow, step=key)
    flow = do(client, flow, op='close')
    old = history(client, flow)
    ref = old['originals'][0]
    expected = client.get(endpoint(flow) + '/originals/' + ref['id']).content
    store = setup[1].state.domains['legal'].store if ref['source_domain'] == 'legal' else setup[1].state.domains['people_admin'].people
    with store.connect() as db:
        original = store.get(ref['native_id'], db)
        original['data']['content_base64'] = 'YnJva2Vu'
        db.execute('UPDATE records SET data=? WHERE id=?', (encoded(original['data']), original['id']))
    assert client.get(BASE + '/cases/' + flow['id'] + '/archive').status_code == 409
    assert history(client, flow) == old, 'Today source must never replace old captured bytes or facts'
    assert client.get(endpoint(flow) + '/originals/' + ref['id']).content == expected
    packet = client.get(endpoint(flow) + '/archive')
    assert packet.status_code == 200, packet.text
    from core.people_lifecycle_history_verify import verify
    checked = verify(BytesIO(packet.content))
    assert checked['historical_only'] is True and checked['observations'] == 4


def test_rebinding_keeps_both_employee_histories_with_no_alias(client, setup):
    a, selection_a = native(client, 'probation')
    b, selection_b = native(client, 'probation')
    flow = do(client, start(client, 'probation', selection_a), step='prepare')
    first = history(client, flow)
    flow = post(client, BASE + '/cases/' + flow['id'] + '/binding',
        cmd(flow, subject_id=selection_b, confirmed=True, reason='合成验证：更正选错的办理对象'))
    flow = do(client, flow, step='prepare')
    saved = history(client, flow)
    assert len(saved['observations']) == 2 and len(saved['originals']) == 2
    assert {row['data']['receipt']['snapshot']['employee']['id'] for row in saved['observations']} == {a['id'], b['id']}
    assert {row['location'] for row in saved['confirmations']} == {'current', 'previous'}
    assert first['observations'][0] == saved['observations'][0]


def test_cross_case_original_is_not_downloadable(client):
    _, selected = native(client, 'probation')
    first = do(client, start(client, 'probation', selected), step='prepare')
    second = do(client, case(client, {'id':first['data']['template_id']}, BASE, subject_id=selected), step='prepare')
    identifier = history(client, first)['originals'][0]['id']
    assert client.get(endpoint(second) + '/originals/' + identifier).status_code == 404


@pytest.mark.parametrize('mutation', ('content', 'receipt', 'owner', 'missing', 'version'))
def test_corrupt_retained_capture_refuses_without_current_backfill(client, setup, mutation):
    _, selected = native(client, 'probation')
    flow = do(client, start(client, 'probation', selected), step='prepare')
    saved = history(client, flow)
    store = setup[1].state.workflows['people'].store
    obs = saved['observations'][0]
    identifier = saved['originals'][0]['id'] if mutation in {'content', 'owner'} else obs['id']
    with store.connect() as db:
        row = store.get(identifier, db)
        if mutation == 'content': row['data']['content_base64'] = 'YnJva2Vu'
        if mutation == 'owner': row['data']['owner_id'] = '00000000-0000-0000-0000-000000000000'
        if mutation == 'receipt': row['data']['receipt']['actor'] = '另一个合成人'
        if mutation == 'missing': db.execute('DELETE FROM records WHERE id=?', (identifier,))
        elif mutation == 'version': db.execute('UPDATE records SET version=2 WHERE id=?', (identifier,))
        else: db.execute('UPDATE records SET data=? WHERE id=?', (encoded(row['data']), identifier))
    before = store.export()
    assert client.get(endpoint(flow)).status_code == 409
    assert client.get(endpoint(flow) + '/archive').status_code == 409
    assert store.export() == before, 'Reading a broken history must not repair or backfill it'


def test_retention_quota_rolls_back_whole_step(client, setup, monkeypatch):
    import core.people_lifecycle_history as retention
    _, selected = native(client, 'probation')
    flow = do(client, start(client, 'probation', selected), step='prepare')
    monkeypatch.setattr(retention, 'MAX_OBSERVATIONS', 1)
    store = setup[1].state.workflows['people'].store
    before = store.export()
    do(client, flow, step='decision', status=409)
    assert store.export() == before


@pytest.mark.parametrize('domain', ('finance', 'admin', 'legal'))
def test_history_domain_gate_and_login(client, domain):
    response = client.get('/api/workflows/' + domain + '/cases/00000000-0000-0000-0000-000000000000/lifecycle-history')
    assert response.status_code == 404


def test_cancel_and_reopen_do_not_replace_original_capture(client):
    _, selected = native(client, 'probation')
    flow = do(client, start(client, 'probation', selected), step='prepare')
    saved = history(client, flow)
    cancelled = do(client, flow, op='cancel')
    assert history(client, cancelled)['observations'] == saved['observations']
    restored = do(client, cancelled, op='reopen')
    assert history(client, restored)['observations'] == saved['observations']
    assert client.get(endpoint(restored) + '/archive').status_code == 200


def test_repeated_command_is_one_capture_not_two(client, setup):
    _, selected = native(client, 'probation')
    flow = start(client, 'probation', selected)
    fresh = client.get(BASE + '/cases/' + flow['id']).json()
    payload = cmd(fresh, action='complete_step', step='prepare', confirmed=True, note='合成验证同一请求重送',
        evidence=[{'description':'已核对合成原件'}], source_fingerprint=fresh['business_check']['fingerprint'])
    first = post(client, BASE + '/cases/' + flow['id'] + '/action', payload)
    before = setup[1].state.workflows['people'].store.export()
    second = post(client, BASE + '/cases/' + flow['id'] + '/action', payload)
    assert second['data'] == first['data']
    assert setup[1].state.workflows['people'].store.export() == before
    assert len(history(client, second)['observations']) == 1


@pytest.mark.parametrize('suffix', ('', '/archive', '/originals'))
def test_revoked_read_never_returns_historical_bytes(client, setup, monkeypatch, suffix):
    import core.people_lifecycle_history as retention
    _, selected = native(client, 'probation')
    flow = do(client, start(client, 'probation', selected), step='prepare')
    saved = history(client, flow)
    auth = setup[1].state.auth
    original = retention.read_history
    def revoked(*args, **kwargs):
        result = original(*args, **kwargs)
        auth.sessions.clear()
        return result
    monkeypatch.setattr(retention, 'read_history', revoked)
    if suffix == '/originals': suffix += '/' + saved['originals'][0]['id']
    store = setup[1].state.workflows['people'].store
    before = store.export()
    response = client.get(endpoint(flow) + suffix)
    assert response.status_code == 401, response.text
    assert 'content_base64' not in response.text and 'observations' not in response.text
    assert store.export() == before


def test_retained_history_refuses_native_database_identity(client, setup):
    _, selected = native(client, 'probation')
    flow = do(client, start(client, 'probation', selected), step='prepare')
    store = setup[1].state.workflows['people'].store
    with store.connect() as db: db.execute("UPDATE identity SET domain='people'")
    assert client.get(endpoint(flow)).status_code == 409


def test_labor_registration_copy_does_not_claim_term_already_started(client):
    definitions = client.get(BASE + '/linked-templates').json()
    labor = next(row['definition'] for row in definitions if row['definition']['code'] == 'B-08-LABOR')
    effective = next(step for step in labor['steps'] if step['key'] == 'effective')
    assert effective['title'] == '核对续签登记结果'
    assert '不表示新合同期间已经开始' in effective['instructions']


@pytest.mark.parametrize('mutation', ('scope', 'case', 'receipt', 'ownership', 'commit', 'binding', 'path', 'foreign_original'))
def test_rehashed_history_packet_still_rejects_inconsistent_linkage(client, mutation):
    _, selected = native(client, 'probation')
    flow = do(client, start(client, 'probation', selected), step='prepare')
    response = client.get(endpoint(flow) + '/archive')
    assert response.status_code == 200, response.text
    with ZipFile(BytesIO(response.content)) as zipped: files = {name:zipped.read(name) for name in zipped.namelist()}
    manifest = json.loads(files.pop('manifest.json'))
    saved = json.loads(files['history/record.json'])
    row = saved['observations'][0]
    proof = saved['case_record']['data']['steps']['prepare']['result']['business']
    if mutation == 'scope': saved['current_native_validated'] = manifest['current_native_validated'] = True
    if mutation == 'case': saved['case_id'] = manifest['case_id'] = '00000000-0000-0000-0000-000000000000'
    if mutation == 'receipt': row['data']['receipt']['actor'] = proof['actor'] = '另一位合成人'
    if mutation == 'ownership':
        for ref in [*saved['originals'], *row['data']['originals']]: ref['owner_id'] = '00000000-0000-0000-0000-000000000000'
        for pin in manifest['files'].values():
            if pin['role'] == 'retained-original': pin['owner_id'] = '00000000-0000-0000-0000-000000000000'
    if mutation == 'commit': row['data']['case_version'] = 999
    if mutation == 'binding': row['data']['binding']['id'] = row['data']['receipt']['id'] = proof['id'] = '00000000-0000-0000-0000-000000000000'
    if mutation == 'path':
        name = next(name for name, pin in manifest['files'].items() if pin['role'] == 'retained-original')
        renamed = 'history/originals/00000000-0000-0000-0000-000000000000.txt'
        files[renamed] = files.pop(name); manifest['files'][renamed] = manifest['files'].pop(name)
    if mutation == 'foreign_original':
        name = next(name for name, pin in manifest['files'].items() if pin['role'] == 'retained-original')
        added = 'history/originals/00000000-0000-0000-0000-000000000000.txt'
        files[added] = files[name]; manifest['files'][added] = {**manifest['files'][name], 'id':'00000000-0000-0000-0000-000000000000'}
    proof['retained_snapshot']['sha256'] = sha256(encoded(row['data']).encode('utf-8')).hexdigest()
    files['history/record.json'] = encoded(saved).encode('utf-8')
    for name, raw in files.items(): manifest['files'][name].update(size=len(raw), sha256=sha256(raw).hexdigest())
    output = BytesIO()
    with ZipFile(output, 'w') as zipped:
        for name, raw in files.items(): zipped.writestr(name, raw)
        zipped.writestr('manifest.json', encoded(manifest))
    from core.people_lifecycle_history_verify import verify
    with pytest.raises((ValueError, KeyError)): verify(BytesIO(output.getvalue()))


def test_genuine_legacy_case_marks_missing_without_inventing_today_material(client, setup, monkeypatch):
    fixture = json.loads(Path(__file__).with_name('fixtures').joinpath('lifecycle-legacy-probation.json').read_text(encoding='utf-8'))
    assert fixture['mode'] == 'synthetic-only'
    assert fixture['source_packet']['sha256'] == 'ec7db18287ced11020c43b4ea597360a6ad0779f3a7db4b6f1db058d261675ef'
    engine = setup[1].state.workflows['people']; flow = fixture['case_record']
    with engine.store.connect() as db:
        assert db.execute('SELECT count(*) FROM records').fetchone()[0] == 0
        assert db.execute('SELECT count(*) FROM events').fetchone()[0] == 0
        db.execute('INSERT INTO records VALUES(?,?,?,?,?)', (flow['id'], flow['kind'], flow['version'], encoded(flow['data']), None))
        for event in fixture['case_events']:
            db.execute('INSERT INTO events VALUES(?,?,?,?,?,?,?)', tuple(event[key] for key in ('seq','object_id','action','version','at','previous','digest')))
    def no_backfill(*args, **kwargs): raise AssertionError('Legacy history must not fetch today originals.')
    monkeypatch.setattr(engine.business, 'original', no_backfill)
    before = engine.store.export()
    saved = history(client, flow)
    assert saved['observations'] == saved['originals'] == []
    assert len(saved['missing_retention']) == 4
    packet = client.get(endpoint(flow) + '/archive')
    assert packet.status_code == 200, packet.text
    from core.people_lifecycle_history_verify import verify
    checked = verify(BytesIO(packet.content))
    assert checked['missing_retention'] == 4 and checked['observations'] == checked['originals'] == 0
    assert engine.store.export() == before
