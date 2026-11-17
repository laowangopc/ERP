"""Document SOP evidence, not contract fulfillment or a database backup."""
from pathlib import Path
import json

from core.archive_bundle import ArchiveBundle, MAX_ARCHIVE_RECORDS, safe_id, suffix
from core.store import Conflict, Missing
from core.workflow_archive import stable_export
from core.workflow_files import unpack_attachment

README = '''# 合同文稿办理交接资料

保存本流程的五步具名核对、当前文稿及已签文件资料，以及曾经改绑的合同历史资料。历史资料即使尚未定稿或已经被替代，也仅作为曾关联的记录保留，不表示当前有效。文稿资料齐全不表示合同履约办结、付款、专业批准、签名真实性或法律效力。
流程只核对原合同已保存的事实，不替你定稿、签署或执行外部操作。资料变化后旧包不会自动更新；交接前应回到工作台重新核对并下载。请只交给有权接收的人。
条款审阅的处理记录也是本次文稿核对依据。未决线索或意见变化须回到原合同重核；旧流程确认、定稿和已签对应记录继续保留，只作历史追溯。
使用可信工作台源码交付的校验器，不运行未知包内程序：python -I -S legal_document_workflow_verify.py 交接资料.zip。该可信程序需与可信 legal_document_archive_verify.py 在同一目录；使用交付的对应名称时，Verify-Contract-Workflow.py 与 Verify-Contract-Documents.py 也需一起来自可信交付。
程序使用标准库、只读、不解压、不联网；PASS 表示材料闭合、字节和关系一致，不是签名或来源认证。不要把本包当数据库备份或恢复输入。
'''


def archive_document_case(workflows, identifier):
    with workflows._lock():
        try:
            envelope = workflows.export_case(identifier)
            row, payload = envelope['payload']['case'], envelope['payload']
            data = row['data']
            binding = data.get('binding') or {}
            if (binding.get('kind') != 'contract_document' or binding.get('domain') != 'legal'
                    or data['status'] != 'completed' or not row.get('business_check', {}).get('closed_current')):
                raise Conflict('文稿办理尚未有效完成，请核对五步及当前文件后再下载交接资料。')
            bundle = ArchiveBundle()
            bundle.json('workflow/record.json', envelope, 'workflow-record')
            def read_commands():
                with workflows.store.connect() as db:
                    return [{'key': item['key'], 'fingerprint': item['fingerprint'], 'result': json.loads(item['result'])}
                            for item in db.execute("SELECT * FROM commands WHERE json_extract(result,'$.id')=? ORDER BY key", (identifier,))]
            commands = read_commands()
            bundle.json('workflow/commands.json', commands, 'retained-workflow-command-proof')
            bundle.guard(read_commands, commands)
            for attachment in payload['attachments']:
                meta, raw = unpack_attachment(attachment, identifier)
                bundle.add('workflow/originals/' + safe_id(attachment['id']) + suffix(meta['filename']), raw,
                           'workflow-original', attachment_id=attachment['id'], filename=meta['filename'],
                           material_key=meta['material_key'])
            current = safe_id(binding['id'])
            selections = {current: binding}
            for event in data['history']:
                previous = event.get('previous')
                if event['action'] == 'binding.updated' and previous:
                    if previous.get('domain') != 'legal' or previous.get('kind') != 'contract_document':
                        raise Conflict('曾关联的文稿资料归属不一致，请保留历史并核对记录。')
                    selections.setdefault(safe_id(previous['id']), previous)
            if len(selections) > MAX_ARCHIVE_RECORDS:
                raise Conflict('曾关联的文稿较多，请联系维护人员分包交接。')
            for selected, value in sorted(selections.items()):
                workflows.business.collect(bundle, value, 'current-binding' if selected == current else 'previous-binding')
            bundle.add('README.md', README.encode('utf-8'), 'instructions')
            bundle.add('Verify-Contract-Workflow.py', Path(__file__).with_name('legal_document_workflow_verify.py').read_bytes(), 'trusted-source-verification-tool')
            bundle.add('Verify-Contract-Documents.py', Path(__file__).with_name('legal_document_archive_verify.py').read_bytes(), 'trusted-source-companion-verification-tool')
            bundle.guard(lambda: stable_export(workflows.export_case(identifier)), stable_export(envelope))
            native = payload['business_snapshot']['snapshot']['contract']
            raw = bundle.finish(format='function-legal-document-workflow-archive/1', domain='legal', mode=workflows.mode,
                workflow={'id': identifier, 'version': row['version'], 'status': data['status']},
                business={'id': current, 'kind': 'contract_document', 'version': native['version'],
                          'workflow_binding': binding, 'fingerprint': row['business_check']['fingerprint']},
                scope='document-sop-current-and-rebound-historical-materials', closed_at_export=True,
                document_current_at_export=True, fulfillment_closed_verified=False,
                professional_approval_verified=False, source_authenticity_verified=False)
            from core.legal_document_workflow_verify import verify_bytes
            verify_bytes(raw)
            return raw
        except (Missing, ValueError, KeyError, TypeError, AttributeError, OSError):
            raise Conflict('当前或曾关联的文稿材料不完整，请打开原合同核对后重新下载。') from None
