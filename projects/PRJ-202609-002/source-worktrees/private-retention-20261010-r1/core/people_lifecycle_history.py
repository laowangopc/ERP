"""Atomic B-08 retention in the workflow DB only; never backfill from current HR."""
import base64
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from uuid import uuid4

from core.archive_bundle import ArchiveBundle, safe_id, suffix
from core.people_lifecycle_history_verify import digest, references, validate_history
from core.store import Conflict, Missing, encoded
from core.workflow_files import MAX_CASE_BYTES, validate_file

MAX_OBSERVATIONS = 256
MAX_METADATA_BYTES = 8 * 1024 * 1024
OBSERVATION_KIND = 'workflow_lifecycle_observation'
ORIGINAL_KIND = 'workflow_lifecycle_original'
MESSAGE = '当时核对资料不完整或已无法核对。请保留旧记录，不能用今天的员工或合同资料补填。'


def identity(db, mode):
    actual = [row[0] for row in db.execute('SELECT domain FROM identity')]
    if actual != ['people' + (':production' if mode == 'production' else '') + ':workflow']:
        raise Conflict('当时资料只能保存在对应的人力流程库，请检查工作区。')


def insert(db, store, kind, data, dedupe=None):
    identifier = str(uuid4())
    db.execute('INSERT INTO records VALUES(?,?,?,?,?)', (identifier, kind, 1, encoded(data), dedupe))
    store.event(db, identifier, 'created', 1)
    return dict(id=identifier, kind=kind, version=1, data=data)


def unpack(row, case_id):
    try:
        data = row['data']
        if row['kind'] != ORIGINAL_KIND or row['version'] != 1 or data['case_id'] != case_id: raise ValueError()
        raw = base64.b64decode(data['content_base64'], validate=True)
        expected = validate_file(data['filename'], raw)
        if any(expected[key] != data[key] for key in ('sha256', 'size', 'filename', 'mime')): raise ValueError()
        return dict(id=row['id'], **{key: value for key, value in data.items() if key != 'content_base64'}), raw
    except (KeyError, TypeError, ValueError): raise Conflict(MESSAGE) from None


def retain_observation(actions, db, case_id, binding, step, receipt, note, native_db):
    """Called inside the existing step transaction; all captures roll back on failure."""
    store = actions.service.people
    identity(db, store.mode)
    case = store.get(case_id, db)
    if case['kind'] != 'workflow_case' or case['data']['status'] != 'active': raise Conflict(MESSAGE)
    existing = [store.row(row) for row in db.execute('SELECT * FROM records WHERE kind=? AND json_extract(data,\'$.case_id\')=?', (OBSERVATION_KIND, case_id))]
    if len(existing) >= MAX_OBSERVATIONS: raise Conflict('本事项留存次数已达到容量上限，请保留已有资料并联系维护人员分案处理。')
    originals = [store.row(row) for row in db.execute('SELECT * FROM records WHERE kind=? AND json_extract(data,\'$.case_id\')=?', (ORIGINAL_KIND, case_id))]
    total = sum(row['data']['size'] for row in originals)
    captured = []
    for ref in receipt['snapshot']['originals']:
        metadata, raw = actions.original(ref['domain'], ref['owner_id'], ref['id'], native_db)
        if any(metadata[key] != ref[key] for key in ('id', 'sha256', 'size', 'filename', 'mime')): raise Conflict(MESSAGE)
        validated = validate_file(metadata['filename'], raw)
        if any(validated[key] != ref[key] for key in ('sha256', 'size', 'filename', 'mime')): raise Conflict(MESSAGE)
        dedupe = ':'.join(('lifecycle-original', case_id, ref['domain'], ref['owner_id'], ref['id'], ref['sha256']))
        prior = db.execute('SELECT * FROM records WHERE dedupe=?', (dedupe,)).fetchone()
        if prior:
            retained, saved = unpack(store.row(prior), case_id)
            if saved != raw or any(retained[key] != ref[key] for key in ('sha256', 'size', 'filename', 'mime')): raise Conflict(MESSAGE)
        else:
            if total + len(raw) > MAX_CASE_BYTES: raise Conflict('本事项留存原件超过容量，请保留已有资料并联系维护人员分包处理。')
            body = dict(case_id=case_id, native_id=ref['id'], source_domain=ref['domain'], owner_id=ref['owner_id'],
                filename=ref['filename'], mime=ref['mime'], size=ref['size'], sha256=ref['sha256'],
                content_base64=base64.b64encode(raw).decode('ascii'))
            row = insert(db, store, ORIGINAL_KIND, body, dedupe)
            retained, _ = unpack(row, case_id); total += len(raw)
        captured.append(retained)
    saved_binding = deepcopy(binding); saved_binding['version'] = receipt['version']
    body = dict(case_id=case_id, case_version=case['version'] + 1, step=step, note=note,
        binding=saved_binding, receipt=deepcopy(receipt), originals=captured)
    if len(encoded(body).encode('utf-8')) > 1024 * 1024 or sum(len(encoded(row['data']).encode('utf-8')) for row in existing) + len(encoded(body).encode('utf-8')) > MAX_METADATA_BYTES:
        raise Conflict('本事项留存资料超过容量，请保留已有核对记录并联系维护人员分案处理。')
    row = insert(db, store, OBSERVATION_KIND, body)
    return dict(id=row['id'], sha256=digest(body), case_id=case_id, step=step)


def read_history(engine, identifier, db):
    if engine.domain != 'people': raise Missing('请从对应人力办理事项查看当时核对资料。')
    identity(db, engine.mode)
    case = engine._typed(identifier, 'workflow_case', db)
    if case['data']['definition']['code'] not in {'B-08-PROBATION', 'B-08-ASSIGNMENT', 'B-08-LABOR'}:
        raise Missing('此入口只用于转正、任职或劳动合同续签的当时核对资料。')
    try:
        actual = references(case); observations, confirmations, missing, originals = [], [], [], {}
        for reference in actual:
            proof = reference['proof']; retained = proof.get('retained_snapshot')
            if not retained:
                missing.append({key: reference[key] for key in ('step', 'location')} | dict(action=proof['action'], at=proof['at']))
                continue
            row = engine.store.get(retained['id'], db); observations.append(row)
            confirmations.append(dict(id=row['id'], step=reference['step'], location=reference['location']))
            for ref in row['data']['originals']:
                metadata, _ = unpack(engine.store.get(ref['id'], db), identifier)
                if metadata != ref: raise ValueError()
                originals[ref['id']] = ref
        all_observations = [row[0] for row in db.execute('SELECT id FROM records WHERE kind=? AND json_extract(data,\'$.case_id\')=?', (OBSERVATION_KIND, identifier))]
        all_originals = [row[0] for row in db.execute('SELECT id FROM records WHERE kind=? AND json_extract(data,\'$.case_id\')=?', (ORIGINAL_KIND, identifier))]
        if set(all_observations) != {row['id'] for row in observations} or set(all_originals) != set(originals): raise ValueError()
        identifiers = [identifier, *all_observations, *all_originals]
        events = [dict(event) for object_id in identifiers for event in db.execute('SELECT * FROM events WHERE object_id=? ORDER BY seq', (object_id,))]
        events.sort(key=lambda event: event['seq'])
        result = dict(format='function-people-lifecycle-history/1', domain='people', mode=engine.mode,
            case_id=identifier, case_version=case['version'], case_status=case['data']['status'], case_record=case,
            observations=sorted(observations,key=lambda row:(row['data']['case_version'],row['id'])), confirmations=confirmations, missing_retention=missing,
            originals=list(originals.values()), events=events, historical_only=True, current_native_validated=False,
            professional_approval_verified=False, source_authenticity_verified=False)
        validate_history(result, lambda original_id: unpack(engine.store.get(original_id, db), identifier))
        return result
    except (ValueError, KeyError, TypeError, Missing): raise Conflict(MESSAGE) from None


def lifecycle_history(engine, identifier):
    with engine._lock(), engine.store.connect() as db: return read_history(engine, identifier, db)


def lifecycle_original(engine, identifier, original_id):
    with engine._lock(), engine.store.connect() as db:
        history = read_history(engine, identifier, db)
        if original_id not in {ref['id'] for ref in history['originals']}: raise Missing('该原件不属于本次当时核对资料，请从对应事项打开。')
        return unpack(engine.store.get(original_id, db), identifier)


README = '''# 人力当时核对材料
保存本事项各次本人核对时的转正、任职或劳动合同续签资料及直接引用的原件。重新核对、改选办理对象或取消流程后，旧留存仍按原对象保留。
这不是当前员工、当前合同状态、完整私密档案或整库备份；查看及下载不会执行批准、签署、岗位调整、付款或专业审核。
旧版本未留存原件的核对会明确列为缺失，不能用今天的资料补填。原件完整性及关联校验不证明资料真实、批准权限或法律有效性。
只交给有权接收的人。使用可信工作台提供的 Verify-History.py 只读核验；不要执行来源不明 ZIP 内的程序。
'''


def archive_lifecycle_history(engine, identifier):
    with engine._lock(), engine.store.connect() as db:
        history = read_history(engine, identifier, db)
        bundle = ArchiveBundle(); bundle.json('history/record.json', history, 'retained-human-observations')
        for ref in history['originals']:
            metadata, raw = unpack(engine.store.get(ref['id'], db), identifier)
            bundle.add('history/originals/' + safe_id(ref['id']) + suffix(ref['filename']), raw, 'retained-original', **metadata)
        bundle.add('README.md', README.encode('utf-8'), 'instructions')
        bundle.add('Verify-History.py', Path(__file__).with_name('people_lifecycle_history_verify.py').read_bytes(), 'verification-tool')
        bundle.sources=[dict(domain='people',kind='workflow_case',id=identifier,version=history['case_version'])]
        raw = bundle.finish(format='function-people-lifecycle-history-archive/1', domain='people', mode=engine.mode,
            scope='retained-human-observations-and-direct-originals', case_id=identifier, case_version=history['case_version'],
            historical_only=True, current_native_validated=False, professional_approval_verified=False, source_authenticity_verified=False)
        from core.people_lifecycle_history_verify import verify
        verify(BytesIO(raw)); return raw
