"""Bounded closed HR workflow materials and directly referenced evidence."""
import base64
from hashlib import sha256
from io import BytesIO
from pathlib import Path

from core.archive_bundle import ArchiveBundle, safe_id, suffix, without_bytes
from core.record_evidence import unpack_original
from core.store import Conflict, Missing
from core.workflow_files import unpack_attachment
from core.workflow_files import MAX_FILE_BYTES
from core.people_workflow_archive_verify import verify, FORMAT, SCOPE


README = '''# 人力流程材料包（限定直接引用范围）

保存本流程、所有流程材料及历史替换、人工结果、提醒和改版反馈；引用制度时保留当前和历史条目、原件及固定来源。关联员工时保留当前员工记录、原件和具名业务动作。
旧绑定和旧条目只作追溯，不代表当前有效；员工当前记录不是其所有历史版本的重建。工资、法务合同、资产和办公账号仅保留流程中的引用，不冒充这些领域的完整档案或真实线下结果。
仅为已结案且当前材料、制度、员工版本均可核对的流程出包；不替代人力专业审核、合法性判断、真实审批、物品/账号办理或工资结算。
使用可信来源的校验器运行 python -I Verify-Archive.py 包路径；只读、不解压、不联网。PASS只证明受限包内完整性，不提供签名或原件真实性证明。未知包内工具不能自证可信。
请仅交给有权接收的人。数据变化后旧下载不会撤回，应回工作台核对并重新下载。
'''


def employee_original(row, employee_id):
    """Read the native employee_id schema without a nested DB transaction."""
    if row['kind'] != 'employee_original' or row['data'].get('employee_id') != employee_id:
        raise Missing('原件不属于这位员工，请重新核对。')
    data = row['data']
    try:
        if len(data['content_base64']) > 4 * ((MAX_FILE_BYTES + 2) // 3):
            raise ValueError()
        raw = base64.b64decode(data['content_base64'], validate=True)
        if not 0 < len(raw) <= MAX_FILE_BYTES or data['size'] != len(raw) or sha256(raw).hexdigest() != data['sha256']:
            raise ValueError()
    except (KeyError, TypeError, ValueError):
        raise Conflict('员工原件完整性检查未通过，请保留记录并重新核对。') from None
    return {'id': row['id'], **{key: value for key, value in data.items() if key != 'content_base64'}}, raw


def archive_people_case(engine, identifier):
    if engine.domain != 'people':
        raise Missing('此材料包只适用于本域人力办理记录。')
    with engine._lock():
        envelope = engine.export_case(identifier)
        row = envelope['payload']['case']
        data = row['data']
        check = row.get('policy_check')
        if (data['status'] != 'completed' or row['missing_materials']
                or 'undecided' in row['applicability'].values()
                or check and (check['problems'] or check['stale_steps']
                              or any(item['status'] != 'provided' for item in check['requirements']))):
            raise Conflict('流程或制度材料尚未有效结案，请重新核对后下载。')
        bundle = ArchiveBundle()
        bundle.json('workflow/record.json', envelope, 'workflow-record')
        for attachment in envelope['payload']['attachments']:
            meta, raw = unpack_attachment(attachment, identifier)
            if attachment['kind'] != 'workflow_attachment':
                raise Conflict('流程原件类型无法核对。')
            bundle.add('workflow/originals/' + safe_id(attachment['id']) + suffix(meta['filename']),
                       raw, 'workflow-original', id=meta['id'], owner_id=identifier,
                       kind=attachment['kind'], filename=meta['filename'], mime=meta['mime'],
                       material_key=meta['material_key'])

        references = ([('current-binding', data['binding'])] if data.get('binding') else [])
        references += [('previous-binding', event['previous']) for event in data['history']
                       if event['action'] == 'binding.updated' and event.get('previous')]
        if references and not engine.business:
            raise Conflict('当前工作区未连接员工台账，无法核对关联原件。')
        records = {}
        if references:
            with engine.store.connect() as db:
                engine.business.verify(db, 'people', data['binding'])
                participant = engine.business.participant(db, 'people')
                for relationship, binding in references:
                    person = participant.get(binding['id'])
                    if binding['domain'] != 'people' or person['kind'] != 'employee':
                        raise Conflict('关联记录不是本域员工，无法生成材料包。')
                    records[person['id']] = person
                    bundle.sources.append({'domain': 'people', 'kind': 'employee',
                        'id': person['id'], 'version': person['version'],
                        'bound_version': binding['version'], 'relationship': relationship})
                for person_id, person in records.items():
                    prefix = 'people/' + safe_id(person_id) + '/'
                    bundle.json(prefix + 'record.json', without_bytes(person), 'employee-record')
                    bundle.guard(lambda object_id=person_id: engine.business.service.people.get(object_id), person)
                    for ref in person['data'].get('originals', []):
                        original = participant.get(ref)
                        # Employee originals use the older employee_id schema,
                        # not RecordEvidence.owner_id. Keep its native guard.
                        meta, raw = employee_original(original, person_id)
                        bundle.add(prefix + 'originals/' + safe_id(ref) + suffix(meta['filename']), raw,
                            'source-original', id=meta['id'], owner_id=person_id,
                            kind=original['kind'], filename=meta['filename'], mime=meta['mime'])
                        bundle.guard(lambda object_id=ref: engine.business.service.people.get(object_id), original)

        snapshot = envelope['payload'].get('policy_snapshot')
        if snapshot:
            for original in snapshot['originals']:
                owner = original['data']['owner_id']
                meta, raw = unpack_original(original, owner, 'hr_policy_original')
                bundle.add('policies/originals/' + safe_id(original['id']) + suffix(meta['filename']), raw,
                    'source-original', id=meta['id'], owner_id=owner, kind=original['kind'],
                    filename=meta['filename'], mime=meta['mime'])
        bundle.add('README.md', README.encode('utf-8'), 'instructions')
        bundle.add('Verify-Archive.py', Path(__file__).with_name('people_workflow_archive_verify.py').read_bytes(), 'verification-tool')
        bundle.guard(lambda: engine.export_case(identifier), envelope)
        raw = bundle.finish(format=FORMAT, domain='people', mode=engine.mode,
            workflow={'id': identifier, 'version': row['version'], 'status': data['status']},
            scope=SCOPE, checked_on=engine.today().isoformat(),
            closed_at_export=True, professional_approval_verified=False)
        try:
            verify(BytesIO(raw))
        except ValueError:
            raise Conflict('流程材料包内部关联无法核对，请保留资料并检查原办理记录。') from None
        return raw
