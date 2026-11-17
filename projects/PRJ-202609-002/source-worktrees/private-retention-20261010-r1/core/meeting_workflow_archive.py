"""Bounded meeting SOP evidence; current native ZIP plus prior direct sources."""
from pathlib import Path

from core.archive_bundle import ArchiveBundle, safe_id, suffix, without_bytes
from core.meeting_archive import archive_meeting
from core.meeting_workflow_actions import CODE
from core.store import Conflict, Missing
from core.workflow_files import unpack_attachment


README = '''# 会议流程材料包（限定直接材料范围）

保存本流程的逐阶段核对、退回/重办与改选会议历史。当前会议保存为独立会议材料 ZIP，含本会议当前与历史纪要、逐轮进展和结果、原件及所选审计事件。曾关联会议仅保存下载时仍留存的台账、直接原件及所选审计；可能未归档或已重新办理，不代表当时或现在有效结案。
不包含其他公司的资料、完整员工/财务/法务档案或全局审计链。站内提醒只是缓存，不代表真实送达、签收或业务完成。
流程确认不重复执行纪要确认、验收或归档；原会议变化后旧下载不被撤回，应返回工作台重新核对并下载。
只运行来自可信工作台源码的程序：python -I Verify-Archive.py 流程材料包.zip 核对外层清单与文件摘要；对 current meeting materials.zip 使用 python -I Verify-Meeting.py 会议材料.zip 核对独立会议包内版次/轮次/原件关系。程序只读、不解压、不联网。未知包内程序不能自证可信。
外层 PASS 仅证明清单和字节一致，不独立证明流程语义、授权或专业适用。会议校验 PASS 也不证明原件真伪、参会人同意或线下实际结果。本包不支持独立导入；恢复仍使用完整本地备份。请仅交给有权接收者。
'''


def archive_meeting_case(workflows, identifier):
    from core.workflow_archive import stable_export
    business = workflows.business
    meetings = business.meeting_workflows.meetings
    with workflows._lock():
        try:
            envelope = workflows.export_case(identifier)
            row = envelope['payload']['case']; data = row['data']
            if (data['definition']['code'] != CODE or data['status'] != 'completed'
                    or not row.get('business_check', {}).get('closed_current')):
                raise Conflict('会议流程尚未有效结案，请对照原会议重新核对各阶段后再下载。')
            current_id = data['binding']['id']
            native = meetings.store.get(current_id)
            raw_meeting = archive_meeting(meetings, current_id)
            bundle = ArchiveBundle()
            bundle.json('workflow/record.json', envelope, 'workflow-record')
            for attachment in envelope['payload']['attachments']:
                meta, raw = unpack_attachment(attachment, identifier)
                bundle.add('workflow/originals/' + safe_id(attachment['id']) + suffix(meta['filename']),
                           raw, 'workflow-original', filename=meta['filename'])
            bundle.add('meeting/' + safe_id(current_id) + '/materials.zip', raw_meeting,
                       'current-native-meeting-materials', meeting_id=current_id)
            bundle.sources.append({'domain': 'admin', 'kind': 'meeting', 'id': current_id,
                'version': native['version'], 'relationship': 'current-binding-nested-materials'})
            bundle.guard(lambda: meetings.store.get(current_id), native)
            previous = {event['previous']['id'] for event in data['history']
                if event['action'] == 'binding.updated' and isinstance(event.get('previous'), dict)
                and event['previous'].get('kind') == 'meeting'} - {current_id}
            for old_id in sorted(previous):
                collect_previous(meetings, bundle, old_id)
            bundle.add('README.md', README.encode('utf-8'), 'instructions')
            bundle.add('Verify-Archive.py', Path(__file__).with_name('archive_verify.py').read_bytes(),
                       'file-integrity-verification-tool')
            bundle.add('Verify-Meeting.py', Path(__file__).with_name('meeting_archive_verify.py').read_bytes(),
                       'nested-meeting-verification-tool')
            bundle.guard(lambda: stable_export(workflows.export_case(identifier)), stable_export(envelope))
            return bundle.finish(format='function-admin-workflow-archive/1', domain='admin', mode=workflows.mode,
                workflow={'id': identifier, 'version': row['version'], 'status': data['status']},
                business={'id': current_id, 'kind': 'meeting', 'version': native['version'],
                          'workflow_binding': data['binding'], 'fingerprint': row['business_check']['fingerprint']},
                scope='linked-meeting-and-previous-source-evidence', closed_at_export=True,
                professional_approval_verified=False, source_authenticity_verified=False,
                outer_verification_scope='file-integrity-only',
                nested_verification_scope='current-native-meeting-materials-and-relationships')
        except (Missing, KeyError, TypeError, ValueError, OSError) as exc:
            if isinstance(exc, Conflict):
                raise
            raise Conflict('当前或曾关联会议资料暂不能核对，请保留历史并检查原件后重新下载。') from None


def collect_previous(meetings, bundle, identifier):
    with meetings.store.connect() as db:
        native = meetings.store.get(identifier, db)
        data = meetings._require_evidence_schema(native)
        if data.get('minutes'):
            meetings._check_evidence(native, db)
        prefix = 'previous-meeting/' + safe_id(identifier) + '/'
        bundle.json(prefix + 'record.json', without_bytes(native), 'previous-meeting-record')
        bundle.sources.append({'domain': 'admin', 'kind': 'meeting', 'id': identifier,
            'version': native['version'], 'relationship': 'previous-binding-currently-retained'})
        bundle.guard(lambda: meetings.store.get(identifier), native)
        objects, metadata = [identifier], []
        for ref in data['originals']:
            original = meetings.store.get(ref, db)
            meta, raw = meetings.evidence.read(identifier, ref, db)
            metadata.append({'id': original['id'], 'kind': original['kind'],
                             'version': original['version'], 'metadata': meta})
            bundle.add(prefix + 'originals/' + safe_id(ref) + suffix(meta['filename']), raw,
                'previous-meeting-original', id=ref, owner_id=identifier, filename=meta['filename'])
            bundle.guard(lambda ref=ref: meetings.store.get(ref), original)
            objects.append(ref)
        bundle.json(prefix + 'originals.json', {'owner_id': identifier, 'originals': metadata},
                    'previous-meeting-original-metadata')
        placeholders = ','.join('?' for _ in objects)
        query = 'SELECT * FROM events WHERE object_id IN (' + placeholders + ') ORDER BY seq'
        events = [dict(event) for event in db.execute(query, objects)]
        bundle.json(prefix + 'audit.json', {'scope': 'selected-object-events-not-complete-global-chain',
                                           'objects': objects, 'events': events}, 'previous-selected-audit')

    # Store.connect begins an immediate transaction. Read the first snapshot on
    # the existing connection; the final race check runs only after it closes.
    def selected_events():
        with meetings.store.connect() as connection:
            return [dict(event) for event in connection.execute(query, objects)]
    bundle.guard(selected_events, events)
