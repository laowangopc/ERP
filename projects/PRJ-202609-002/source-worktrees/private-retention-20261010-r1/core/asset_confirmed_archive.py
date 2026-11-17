"""Archive retained HR confirmations without substituting today's employee or policy facts."""
from io import BytesIO

from core.archive_bundle import ArchiveBundle, safe_id
from core.asset_confirmation import ASSET_CONFIRMATION_SCOPE, validate_asset_confirmation_history
from core.asset_confirmed_archive_verify import (FORMAT, confirmation_original_index,
    confirmation_original_path, confirmation_sources, source, verify)
from core.asset_confirmed_history import read_asset_confirmed_history
from core.store import Conflict, encoded

README = '''# 资产当时办理材料包

保存本事项实际留下的资产办理前后资料、本人确认、当时步骤输入及直接引用的资产和流程原件；保留当前及旧步骤结果。领用、归还、重新领用或员工后续变更，不会替换旧记录。
本包只记录当时保存的事实，不证明资产现在的库存、状况或保管人；未结案或已取消不等于办理完成，也不会自动撤销实际领用、归还或处置。未保存的旧快照不能用今天的台账补造。
不是完整资产生命周期或员工档案，不包含未直接引用的采购、付款、盘点、维修、报废审批及外部签收；领用员工仅保留当时资格所需的最小信息。专业判断、批准权限及线下实物仍须有权人员核对。
请只交给有权接收的人。资料以后发生变化，旧下载不会撤回。
使用可信来源校验器运行 python -I Verify-Archive.py 包路径；只读、不解压、不联网。PASS只核对受限包内关系和完整性，不提供可信签名、来源真实性或专业审批证明。不要执行来源不明ZIP中的脚本。
'''


def archive_asset_confirmed_history(engine, identifier):
    with engine._lock(), engine.store.connect() as db:
        history, case, events, originals = read_asset_confirmed_history(engine, identifier, db)
        snapshots = history['asset_snapshots']
        contexts = validate_asset_confirmation_history(case, snapshots, events)
        summary = {key: value for key, value in history.items() if key != 'asset_snapshots'}
        payload = {'format': 'function-asset-confirmed-case/1', 'domain': 'admin', 'mode': engine.mode,
                   'case': case, 'events': events, 'summary': summary}
        from core.employee_confirmation import confirmation_digest
        bundle = ArchiveBundle()
        bundle.json('workflow/record.json', {'payload': payload, 'sha256': confirmation_digest(payload)},
                    'confirmed-workflow-record')
        for snapshot in snapshots:
            bundle.json('confirmations/' + safe_id(snapshot['id']) + '/record.json', snapshot,
                        'asset-confirmation', id=snapshot['id'], kind=snapshot['kind'])
        for snapshot in snapshots:
            for metadata in [*snapshot['data']['asset_originals'], *snapshot['data']['workflow_originals']]:
                _, raw = originals[metadata['id']]
                index = confirmation_original_index(metadata)
                bundle.add(confirmation_original_path(metadata), raw, index['role'],
                           **{key: value for key, value in index.items() if key not in {'role', 'size', 'sha256'}})
        bundle.sources = confirmation_sources(case, snapshots, contexts)
        bundle.add('README.md', README.encode('utf-8'), 'instructions')
        bundle.add('Verify-Archive.py', source(), 'verification-tool')
        bundle.guard(lambda: engine._typed(identifier, 'workflow_case', db), case)
        bundle.guard(lambda: read_asset_confirmed_history(engine, identifier, db)[0], history)
        raw = bundle.finish(format=FORMAT, domain='admin', mode=engine.mode,
            workflow={'id': identifier, 'version': case['version'], 'status': case['data']['status']},
            scope=ASSET_CONFIRMATION_SCOPE, checked_on=engine.today().isoformat(), historical_only=True,
            case_completed=history['case_completed'], current_asset_validated=False,
            professional_approval_verified=False)
        try:
            verify(BytesIO(raw))
        except ValueError:
            raise Conflict('资产当时办理材料包未能完整整理，请保留旧记录并重新打开本次事项核对。') from None
        return raw
