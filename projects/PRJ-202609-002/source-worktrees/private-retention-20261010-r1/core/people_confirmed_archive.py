"""Archive retained HR confirmations without substituting today's employee or policy facts."""
from io import BytesIO

from core.archive_bundle import ArchiveBundle, safe_id
from core.employee_confirmation import CONFIRMATION_SCOPE, validate_employee_confirmation_history
from core.people_confirmed_archive_verify import (FORMAT, confirmation_original_index,
    confirmation_original_path, confirmation_sources, source, verify)
from core.people_confirmed_history import read_people_confirmed_history
from core.store import Conflict, encoded

README = '''# 当时确认材料包

保存本事项实际留下的员工办理前后资料、本人确认、当时步骤输入及直接引用的员工和流程原件；包含当前步骤及已保留的旧步骤确认。员工后来的资料、当前制度或下一次办理不会替换旧确认。
本包只记录当时保存的事实，不证明员工现在的状态，不把未结案或已取消的事项当作完成，也不自动撤销已执行的人事动作。没有保存过的旧快照不会按今天的台账补造。
不是员工全部历史档案或公司完整档案。未直接引用的流程材料、制度原件、劳动合同、工资、资产、办公账号及外部签收不在本包完整归档范围；专业判断及线下真实性仍须有权人员核对。
请只交给有权接收的人。资料以后发生变化，旧下载不会撤回。
使用可信来源校验器运行 python -I Verify-Archive.py 包路径；只读、不解压、不联网。PASS只核对受限包内关系和完整性，不提供可信签名、来源真实性或专业审批证明。不要执行来源不明ZIP中的脚本。
'''


def archive_people_confirmed_history(engine, identifier):
    with engine._lock(), engine.store.connect() as db:
        history, case, events, originals = read_people_confirmed_history(engine, identifier, db)
        snapshots = history['employee_snapshots']
        contexts = validate_employee_confirmation_history(case, snapshots, events)
        summary = {key: value for key, value in history.items() if key != 'employee_snapshots'}
        payload = {'format': 'function-people-confirmed-case/1', 'domain': 'people', 'mode': engine.mode,
                   'case': case, 'events': events, 'summary': summary}
        from core.employee_confirmation import confirmation_digest
        bundle = ArchiveBundle()
        bundle.json('workflow/record.json', {'payload': payload, 'sha256': confirmation_digest(payload)},
                    'confirmed-workflow-record')
        for snapshot in snapshots:
            bundle.json('confirmations/' + safe_id(snapshot['id']) + '/record.json', snapshot,
                        'employee-confirmation', id=snapshot['id'], kind=snapshot['kind'])
        for snapshot in snapshots:
            for metadata in [*snapshot['data']['originals'], *snapshot['data']['workflow_originals']]:
                _, raw = originals[metadata['id']]
                index = confirmation_original_index(metadata)
                bundle.add(confirmation_original_path(metadata), raw, index['role'],
                           **{key: value for key, value in index.items() if key not in {'role', 'size', 'sha256'}})
        bundle.sources = confirmation_sources(case, snapshots, contexts)
        bundle.add('README.md', README.encode('utf-8'), 'instructions')
        bundle.add('Verify-Archive.py', source(), 'verification-tool')
        bundle.guard(lambda: engine._typed(identifier, 'workflow_case', db), case)
        bundle.guard(lambda: read_people_confirmed_history(engine, identifier, db)[0], history)
        raw = bundle.finish(format=FORMAT, domain='people', mode=engine.mode,
            workflow={'id': identifier, 'version': case['version'], 'status': case['data']['status']},
            scope=CONFIRMATION_SCOPE, checked_on=engine.today().isoformat(), historical_only=True,
            case_completed=history['case_completed'], current_employee_validated=False,
            professional_approval_verified=False)
        try:
            verify(BytesIO(raw))
        except ValueError:
            raise Conflict('当时确认材料包未能完整整理，请保留旧记录并重新打开本次事项核对。') from None
        return raw
