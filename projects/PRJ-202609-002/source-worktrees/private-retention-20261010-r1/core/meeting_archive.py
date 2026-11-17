"""Bounded material ZIP for the meeting only; never mutate state while reading."""
from io import BytesIO
from pathlib import Path

from core.archive_bundle import ArchiveBundle, safe_id, suffix, without_bytes
from core.store import Conflict
from core.meeting_archive_verify import verify, FORMAT, SCOPE, AUDIT_SCOPE


README = '''# 会议材料包（本会议直接材料范围）

包含当前与历史纪要、确认记录、各决议的逐轮进展/验收/重开、固定原件、参会清单及逐位回复（如已登记）、已存在的站内提醒快照和所选对象的审计事件。不保存其他会议、员工、薪资、法务合同或完整公司全局审计链；审计事件的全局前链可能跨越未打包对象，不能把本包称为全局链复核成功。
站内提醒是当前缓存快照，可能尚未重新扫描；不以已读、已发站内通知或缓存状态冒充真实送达、业务完成或参会人签收。
只有已逐项验收并实际归档、当前与历史原件/版次均可核对的新证据会议可以下载。若会议登记了参会清单，只有当前纪要版本的所有参会人回复均已留痕时才能通过本包校验；旧文本会议不能自动补造原件或冒充新版。
使用可信来源的校验器：python -I Verify-Archive.py 包路径。只读、不解压、不联网。未知包内程序不能自证可信。
PASS仅证明限定包内完整性和关联，不证明原件真伪、授权、专业批准、参会人同意或线下结果。下载后数据变化不会撤回旧包，应回工作台核对后重新下载。请仅交给有权接收者。
'''


def archive_meeting(service, object_id):
    with service.lock, service.store.connect() as db:
        row = service.store.get(object_id, db)
        data = service._require_evidence_schema(row)
        if data['status'] != 'archived' or not data['decisions'] or any(
                item['status'] != 'accepted' for item in data['decisions']):
            raise Conflict('请先核对纪要、逐项验收并归档会议，再下载材料包。')
        service._check_evidence(row, db)
        bundle = ArchiveBundle()
        bundle.json('meeting/record.json', without_bytes(row), 'meeting-record')
        bundle.sources.append({'domain': 'admin', 'kind': 'meeting', 'id': row['id'],
                               'version': row['version'], 'relationship': 'primary'})
        bundle.guard(lambda: service.store.get(object_id, db), row)
        objects, original_rows = [row['id']], []
        for ref in data['originals']:
            original = service.store.get(ref, db)
            meta, raw = service.evidence.read(object_id, ref, db)
            original_rows.append({'id': original['id'], 'kind': original['kind'],
                                  'version': original['version'], 'metadata': meta})
            path = 'meeting/originals/' + safe_id(ref) + suffix(meta['filename'])
            bundle.add(path, raw, 'meeting-original', id=meta['id'], owner_id=object_id,
                       kind=original['kind'], filename=meta['filename'], mime=meta['mime'])
            bundle.sources.append({'domain': 'admin', 'kind': original['kind'], 'id': ref,
                                   'version': original['version'], 'relationship': 'meeting-original'})
            bundle.guard(lambda ref=ref: service.store.get(ref, db), original)
            objects.append(ref)
        bundle.json('meeting/originals.json', {'owner_id': object_id, 'originals': original_rows}, 'original-metadata')

        def reminders():
            return [service.store.row(item) for item in db.execute(
                "SELECT * FROM records WHERE kind='meeting_reminder' AND json_extract(data,'$.case_id')=? ORDER BY id", (object_id,))]
        reminder_rows = reminders()
        bundle.json('meeting/reminders.json', {'scope': 'cached-in-app-reminders-no-external-delivery',
                    'may_need_refresh': True, 'records': without_bytes(reminder_rows)}, 'reminder-snapshot')
        bundle.guard(reminders, reminder_rows)
        for reminder in reminder_rows:
            objects.append(reminder['id'])
            bundle.sources.append({'domain': 'admin', 'kind': reminder['kind'], 'id': reminder['id'],
                'version': reminder['version'], 'relationship': 'cached-meeting-reminder'})

        def selected_events():
            placeholders = ','.join('?' for _ in objects)
            return [dict(item) for item in db.execute(
                'SELECT * FROM events WHERE object_id IN (' + placeholders + ') ORDER BY seq', objects)]
        events = selected_events()
        bundle.json('meeting/audit.json', {'domain': 'admin', 'scope': AUDIT_SCOPE,
                                         'objects': objects, 'events': events}, 'selected-audit')
        bundle.guard(selected_events, events)
        bundle.add('README.md', README.encode('utf-8'), 'instructions')
        bundle.add('Verify-Archive.py', Path(__file__).with_name('meeting_archive_verify.py').read_bytes(), 'verification-tool')
        raw = bundle.finish(format=FORMAT, scope=SCOPE, domain='admin', mode=service.store.mode,
            meeting={'id': object_id, 'version': row['version'], 'status': data['status']},
            closed_at_export=True, professional_approval_verified=False, source_authenticity_verified=False,
            reminder_snapshot_may_need_refresh=True)
        try:
            verify(BytesIO(raw))
        except ValueError:
            raise Conflict('会议材料、历史版次或审计关联无法核对，请保留原记录并重新检查。') from None
        return raw
