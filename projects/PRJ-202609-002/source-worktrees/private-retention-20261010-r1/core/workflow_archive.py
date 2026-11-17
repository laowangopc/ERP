"""Closed SOP archives and their bounded cross-domain evidence graphs."""
from copy import deepcopy
from pathlib import Path
from core.archive_bundle import ArchiveBundle, safe_id, suffix
from core.store import Conflict, Missing
from core.workflow_files import unpack_attachment


README = '''# 财务流程归档包

包含本流程的办理记录、原件及历史版本。报销和往来流程附实际收付款与退款依据、结算/解除历史，以及直接引用的采购、合同和发票原件。月度交接流程附每一轮实际交付月包、签收、退回、补件及最终接收依据。曾经改绑的财务对象与旧来源也保留，不能把历史记录当作当前有效依据。交接结果由本人依据实际沟通登记，不是对方在线签名，也不是记账报税凭证。

manifest.json 逐项列出文件大小、SHA-256、资料用途及来源编号。核对时检查文件清单是否完整，再计算各文件 SHA-256 与清单比对。下载响应另提供整个 ZIP 的 SHA-256；这些校验用于发现变化，不是数字签名、税务认证或法律真实性证明。

可使用已安装的 Python 运行独立校验程序：python Verify-Archive.py "归档包.zip"。程序不解压、不修改文件、不联网；PASS 仅说明包内清单和内容一致。请使用可信工作台交付的校验程序，不能仅凭来源不明包内自带的程序建立信任。

每份包只证明导出时已检查的状态。重新办理、修改关联资料后，旧下载文件不会被撤回；再次交接前请回工作台核对并重新下载，以新的流程版本和归档编号为准。

合同由粘贴文本建立时，仅有录入的文本，包内会明确标识，不冒充签署原件。银行 CSV 保留完整原始内容，可能包含该文件中的其他流水；仅附与本业务资金有关的匹配记录，不代表整批银行业务已结清。不包含其他无关报销、资金或公司全部台账；采购记录中的资产编号是业务引用，不替代完整资产档案。单对象事件是全域审计链的摘录，不是整个公司审计链备份。

本包含财务、合同及个人资料，仅交给有权接收的人，并在安全位置保存。
'''


GENERIC_README = '''# 流程办理记录归档包

本包只保存这条流程在导出时的办理记录、审计事件、提醒/反馈记录以及本流程直接上传的原件。它不包含财务、人力、法务或行政台账的完整档案，也不证明付款、签署、用印、交付、入职/离职或其他线下业务结果。若流程有关联业务对象，本包只保留流程中的关联引用；专业业务证据应使用对应职能的专属归档包。

归档包仅在流程已完成、必填材料齐全、步骤结果有依据且当前可核对时生成。导出是只读操作，不会替用户结案或执行外部动作。manifest.json 逐项列出文件大小和 SHA-256；包内 Verify-Archive.py 只做结构与完整性核对，不是数字签名、专业审核、法律意见或原件真实性认证。

请使用可信工作台提供的校验程序运行 python Verify-Archive.py "归档包.zip"，并只把包交给有权接收的人。资料变化后旧下载不会撤回，再交接前应返回工作台重新核对并重新下载。
'''


def stable_export(envelope):
    payload = deepcopy(envelope['payload'])
    if payload.get('business_snapshot'):
        payload['business_snapshot'].pop('exported_at', None)
    return payload


def _case_data(workflows, identifier):
    return workflows._typed(identifier, 'workflow_case')['data']


def archive_case(workflows, identifier):
    if workflows.unresolved_incidents(identifier):
        raise Conflict('这条流程仍有未解决异常，不能生成结案归档包。请重新打开办理，核对并解决原异常后再结案下载。')
    data = _case_data(workflows, identifier)
    code = data.get('definition', {}).get('code')
    if workflows.domain == 'admin' and workflows.business and code == 'B-11-INVENTORY':
        from core.asset_inventory_workflow import archive_inventory_case
        return archive_inventory_case(workflows, identifier)
    if workflows.domain == 'admin' and workflows.business and code == 'B-11-REPAIR':
        from core.asset_repair_workflow import archive_repair_case
        return archive_repair_case(workflows, identifier)
    if workflows.domain == 'people':
        if code == 'H10-PAYROLL' and workflows.business:
            from core.payroll_workflow_archive import archive_payroll_case
            return archive_payroll_case(workflows, identifier)
        from core.people_lifecycle_workflow import CODES, archive_lifecycle_case
        if code in CODES and workflows.business:
            return archive_lifecycle_case(workflows, identifier)
        from core.people_workflow_archive import archive_people_case
        return archive_people_case(workflows, identifier)
    if workflows.domain == 'legal' and workflows.business and data.get('binding'):
        return archive_legal_case(workflows, identifier)
    if (workflows.domain == 'admin' and workflows.business and data.get('binding')
            and code in {'B-10-LINKED', 'B-12-LINKED', 'B-13-LINKED', 'B-14-LINKED'}):
        return archive_admin_case(workflows, identifier)
    if (workflows.domain == 'finance' and workflows.business and data.get('binding')
            and hasattr(workflows.business, 'finance')):
        return _archive_finance_case(workflows, identifier)
    return archive_generic_case(workflows, identifier)


def _archive_finance_case(workflows, identifier):
    from core.receipt_correction_archive import FinanceArchive
    with workflows._lock():
        workflows._typed(identifier, 'workflow_case')
        try:
            envelope = workflows.export_case(identifier)
        except Missing:
            raise Conflict('流程关联资料不完整，请先检查原记录再下载。') from None
        row = envelope['payload']['case']; data = row['data']
        if not data.get('binding') or data['status'] != 'completed' or not row.get('business_check', {}).get('closed_current'):
            raise Conflict('流程尚未有效结案，请先核对实际财务结果并完成流程后再下载。')
        bundle = ArchiveBundle()
        bundle.json('workflow/record.json', envelope, 'workflow-record')
        for attachment in envelope['payload']['attachments']:
            meta, raw = unpack_attachment(attachment, identifier)
            bundle.add('workflow/originals/' + safe_id(attachment['id']) + suffix(meta['filename']), raw,
                       'workflow-original', filename=meta['filename'], material_key=meta['material_key'])
        collector = FinanceArchive(workflows.business.finance, bundle)
        def collect(binding, relationship='current-binding'):
            if binding['kind']=='handover':
                workflows.business.finance.handovers.source.collect(bundle,binding,relationship)
            else: collector.subject(binding,relationship)
        try:
            collect(data['binding'])
            for event in data['history']:
                if event['action'] == 'binding.updated' and event.get('previous'):
                    collect(event['previous'], 'previous-binding')
        except (Missing, KeyError, OSError):
            raise Conflict('关联或历史资料不完整，请检查原记录后重新下载。') from None
        bundle.add('README.md', README.encode('utf-8'), 'instructions')
        from core.archive_verify import source as trusted_verification_source
        bundle.add('Verify-Archive.py', trusted_verification_source(), 'verification-tool')
        bundle.guard(lambda: stable_export(workflows.export_case(identifier)), stable_export(envelope))
        native = envelope['payload']['business_snapshot']['snapshot'][data['binding']['kind']]
        return bundle.finish(format='function-finance-workflow-archive/1', domain='finance', mode=workflows.mode,
            workflow={'id': identifier, 'version': row['version'], 'status': data['status']},
            business={'id': native['id'], 'kind': native['kind'], 'version': native['version'],
                      'workflow_binding': data['binding'], 'fingerprint': row['business_check']['fingerprint']},
            scope='linked-finance-and-direct-source-evidence', closed_at_export=True)


def archive_generic_case(workflows, identifier):
    """Export a completed workflow when no specialized business archive applies.

    This is intentionally a workflow-only package.  It is useful for generic
    admin/legal/finance templates and for cases whose business connector is not
    available, while keeping the stronger domain-specific archives unchanged.
    """
    summary = workflows.closeout_summary(identifier)
    if summary['blockers']:
        raise Conflict('流程尚未有效结案，请先完成步骤、补齐材料并重新核对后再下载。')
    with workflows._lock():
        try:
            envelope = workflows.export_case(identifier)
        except Missing:
            raise Conflict('流程记录不完整，请刷新后重新下载。') from None
        row = envelope['payload']['case']; data = row['data']
        if data['status'] != 'completed' or row.get('missing_materials'):
            raise Conflict('流程材料尚未有效结案，请先核对后再下载。')
        bundle = ArchiveBundle()
        bundle.json('workflow/record.json', envelope, 'workflow-record')
        for attachment in envelope['payload']['attachments']:
            meta, raw = unpack_attachment(attachment, identifier)
            bundle.add('workflow/originals/' + safe_id(attachment['id']) + suffix(meta['filename']), raw,
                       'workflow-original', attachment_id=attachment['id'], filename=meta['filename'],
                       mime=meta['mime'], material_key=meta['material_key'])
        bundle.add('README.md', GENERIC_README.encode('utf-8'), 'instructions')
        bundle.add('Verify-Archive.py', Path(__file__).with_name('archive_verify.py').read_bytes(),
                   'verification-tool')
        bundle.guard(lambda: stable_export(workflows.export_case(identifier)), stable_export(envelope))
        binding = data.get('binding')
        business = {
            'id': binding.get('id') if binding else None,
            'kind': binding.get('kind') if binding else None,
            'version': binding.get('version') if binding else None,
            'workflow_binding': binding,
        }
        return bundle.finish(
            format='function-workflow-archive/1', domain=workflows.domain, mode=workflows.mode,
            workflow={'id': identifier, 'version': row['version'], 'status': data['status']},
            business=business, scope='workflow-record-and-direct-evidence',
            closed_at_export=True, professional_approval_verified=False,
            source_authenticity_verified=False)


def archive_admin_case(workflows, identifier):
    """Package a closed B-14 review with current and prior admin-native evidence."""
    from core.archive_bundle import without_bytes
    business = workflows.business
    with workflows._lock():
        if workflows._typed(identifier, 'workflow_case')['data']['definition']['code'] == 'B-10-LINKED':
            from core.purchase_workflow_archive import archive_purchase_case
            return archive_purchase_case(workflows, identifier)
        if workflows._typed(identifier, 'workflow_case')['data']['definition']['code'] == 'B-12-LINKED':
            from core.renewal_workflow_archive import archive_renewal_case
            return archive_renewal_case(workflows, identifier)
        if workflows._typed(identifier, 'workflow_case')['data']['definition']['code'] == 'B-13-LINKED':
            from core.meeting_workflow_archive import archive_meeting_case
            return archive_meeting_case(workflows, identifier)
        envelope = workflows.export_case(identifier)
        row = envelope['payload']['case']; data = row['data']
        if (data['definition']['code'] != 'B-14-LINKED' or data['status'] != 'completed'
                or not row.get('business_check', {}).get('closed_current')):
            raise Conflict('流程尚未有效结案，请核对文件档案、用印结果和借还后再下载。')
        bundle = ArchiveBundle()
        bundle.json('workflow/record.json', envelope, 'workflow-record')
        for attachment in envelope['payload']['attachments']:
            meta, raw = unpack_attachment(attachment, identifier)
            bundle.add('workflow/originals/' + safe_id(attachment['id']) + suffix(meta['filename']),
                       raw, 'workflow-original', filename=meta['filename'])

        current_document = data['binding']['id']
        documents = {current_document}
        for event in data['history']:
            previous = event.get('previous')
            if event['action'] == 'binding.updated' and isinstance(previous, dict) and previous.get('kind') == 'document_archive':
                documents.add(previous['id'])
        for document_id in sorted(documents):
            with business.service.admin.connect() as db:
                document = business.documents.row(document_id, db)
                if document_id == current_document:
                    check = business.documents.check(document, db)
                    if not check['current'] or check['borrowed']:
                        raise Conflict('当前文件档案已变化，请核对归档与借还后重新下载。')
                prefix = 'document/' + safe_id(document_id) + '/'
                bundle.json(prefix + 'record.json', without_bytes(document), 'document-register')
                for ref in document['data']['originals']:
                    meta, raw = business.documents.files.read(document_id, ref, db)
                    bundle.add(prefix + 'originals/' + safe_id(ref) + suffix(meta['filename']), raw,
                               'document-original', filename=meta['filename'])
                events = [dict(item) for item in db.execute(
                    'SELECT * FROM events WHERE object_id=? ORDER BY seq', (document_id,))]
                bundle.json(prefix + 'events.json', events, 'document-audit')
                bundle.sources.append({'domain': 'admin', 'kind': 'document_archive', 'id': document_id,
                    'version': document['version'], 'relationship': 'current-binding' if document_id == current_document else 'previous-binding'})

        current_seal = data['materials'].get('seal_id') if data['materials'].get('handling') == '需要用印' else None
        seals = {current_seal} if current_seal else set()
        for event in data['history']:
            if event['action'] == 'materials.updated':
                previous = event.get('previous', {})
                if previous.get('seal_id'):
                    seals.add(previous['seal_id'])
        for seal_id in sorted(seals):
            if seal_id == current_seal:
                with business.service.admin.connect() as db:
                    seal = business.seals.row(seal_id, db)
                    if seal['data']['status'] != 'archived' or seal['data'].get('borrow'):
                        raise Conflict('当前用印档案已变化，请先核对归档与借还。')
                business.seals.collect(bundle, seal_id)
                continue
            with business.service.admin.connect() as db:
                seal = business.seals.row(seal_id, db)
                prefix = 'seal/' + safe_id(seal_id) + '/'
                bundle.json(prefix + 'record.json', without_bytes(seal), 'previous-seal-register')
                for ref in seal['data'].get('originals', []):
                    meta, raw = business.seals.files.read(seal_id, ref, db)
                    bundle.add(prefix + 'originals/' + safe_id(ref) + suffix(meta['filename']),
                               raw, 'previous-seal-original', filename=meta['filename'])
                events = [dict(item) for item in db.execute(
                    'SELECT * FROM events WHERE object_id=? ORDER BY seq', (seal_id,))]
                bundle.json(prefix + 'events.json', events, 'previous-seal-audit')
                bundle.sources.append({'domain': 'admin', 'kind': 'seal', 'id': seal_id,
                    'version': seal['version'], 'relationship': 'previous-seal-selection'})

        instructions = '''# 用印与文件档案流程归档包

本包包含流程记录、当前与曾关联的文件档案原件及审计事件。需用印时还包含当前用印申请、授权依据、实际用印结果和曾选择的用印记录。当前用印若关联合同，合同原文随用印记录一同收录；历史用印所关联合同仅保留其引用，不代表合同当前有效。

流程只核对台账与原件，不代替本人批准、线下盖章、编号归档或借还实物交接。历史文件和曾选用印仅供追溯，不代表当前有效。

可使用可信工作台的 Verify-Archive.py 校验包内清单与 SHA-256。校验不是数字签名、法律真实性或印章真伪证明。包只代表下载时的状态；资料变化后，应返回工作台重新核对并下载。请仅交给有权接收的人。
'''
        bundle.add('README.md', instructions.encode('utf-8'), 'instructions')
        bundle.add('Verify-Archive.py', Path(__file__).with_name('archive_verify.py').read_bytes(),
                   'verification-tool')
        bundle.guard(lambda: stable_export(workflows.export_case(identifier)), stable_export(envelope))
        return bundle.finish(format='function-admin-workflow-archive/1', domain='admin', mode=workflows.mode,
            workflow={'id': identifier, 'version': row['version'], 'status': data['status']},
            business={'id': current_document, 'kind': 'document_archive',
                      'workflow_binding': data['binding'], 'seal_id': current_seal,
                      'fingerprint': row['business_check']['fingerprint']},
            scope='linked-document-and-seal-evidence', closed_at_export=True)


def archive_legal_case(workflows,identifier):
    with workflows._lock():
        initial=workflows._typed(identifier,'workflow_case')
        if (initial['data'].get('binding') or {}).get('kind')=='contract_review':
            from core.legal_review_workflow_archive import archive_review_case
            return archive_review_case(workflows,identifier)
        if (initial['data'].get('binding') or {}).get('kind')=='contract_document':
            from core.legal_document_workflow_archive import archive_document_case
            return archive_document_case(workflows,identifier)
        try:envelope=workflows.export_case(identifier)
        except Missing:raise Conflict('关联合同资料不完整，请先检查原记录再下载。') from None
        row=envelope['payload']['case'];data=row['data']
        if not data.get('binding') or not row.get('business_check',{}).get('closed_current'):
            raise Conflict('流程尚未有效结案，请核对合同实际履约和归档结果后再下载。')
        bundle=ArchiveBundle();bundle.json('workflow/record.json',envelope,'workflow-record')
        for attachment in envelope['payload']['attachments']:
            meta,raw=unpack_attachment(attachment,identifier)
            bundle.add('workflow/originals/'+safe_id(attachment['id'])+suffix(meta['filename']),raw,'workflow-original',filename=meta['filename'])
        try:
            workflows.business.collect(bundle,data['binding'])
            for event in data['history']:
                if event['action']=='binding.updated' and event.get('previous'):
                    workflows.business.collect(bundle,event['previous'],'previous-binding')
        except (Missing,KeyError,OSError):
            raise Conflict('当前或历史合同资料不完整，请检查原记录再下载。') from None
        instructions='''# 合同履约流程归档包

本包含流程办理、合同原文/导入原件、逐项履约依据、历史版本和曾关联的合同；粘贴文本不冒充签署原件。请只交给有权接收的人。
流程核对不代替签署、用印、实际付款、续约或法律判断。历史合同可能未办结或已被替代，仅作追溯，不冒充当前有效合同。
使用可信工作台提供的Python校验程序运行 python Verify-Archive.py 包路径。校验仅证明文件与清单一致，不是签名或法律真实性认证。
包代表下载时状态，重新办理不会撤回已下载旧包；交接前请返回工作台重新核对并下载。
'''
        bundle.add('README.md',instructions.encode('utf-8'),'instructions')
        from core.legal_workflow_resolution import LWR_INDEX
        entries=[]
        for name,entry in sorted(bundle.index.items()):
            if entry['role']=='legal-workflow-resolution-ledger':
                import json
                ledger=json.loads(bundle.files[name].decode('utf-8'))
                entries.append({'contract_id':entry['contract_id'],'path':name,'scope':entry['scope'],
                    'record_ids':[item['id'] for item in ledger['records']],'count':len(ledger['records'])})
        bundle.json(LWR_INDEX,{'schema':'function-legal-workflow-resolution-index/1',
            'current_contract_id':data['binding']['id'],'ledgers':entries},'legal-workflow-resolution-index')
        from core.archive_verify import legal_workflow_source
        bundle.add('Verify-Archive.py',legal_workflow_source(),'verification-tool')
        bundle.guard(lambda:stable_export(workflows.export_case(identifier)),stable_export(envelope))
        native=envelope['payload']['business_snapshot']['snapshot']['contract']
        return bundle.finish(format='function-legal-workflow-archive/2',domain='legal',mode=workflows.mode,
            workflow={'id':identifier,'version':row['version'],'status':data['status']},
            business={'id':native['id'],'kind':'contract','version':native['version'],
                      'workflow_binding':data['binding'],'fingerprint':row['business_check']['fingerprint']},
            scope='linked-contract-decisions-and-historical-evidence',closed_at_export=True,
            professional_approval_verified=False,source_authenticity_verified=False)
