"""Closed B-05 review evidence; signature and fulfillment are different facts."""
import json
from pathlib import Path

from core.archive_bundle import ArchiveBundle, MAX_ARCHIVE_RECORDS, safe_id
from core.legal_review_workflow import CODE, KIND, validate_definition
from core.store import Conflict, Missing
from core.workflow_archive import stable_export

README = '''# 合同审查与定稿资料

本包保存本流程四步具名核对、本人定稿、合同正文及直接原件、修订和审阅依据，以及曾经改选合同的留存资料。历史合同仅供追溯，不冒充当前审查对象。内层使用留存资料格式保存未签文稿；外层另行核对本次审查与本人定稿，不能把留存标记解释为已经签署。
审查结束不代表合同已经签署、履约或付款；不证明法律效力、批准权限、签名或资料来源真实。本包不是公司完整备份或恢复输入。只交给有权接收的人。资料变化后旧下载不会撤回，交接前请回工作台重新核对并下载。

使用可信工作台交付的校验程序：python -I -S legal_review_workflow_verify.py 资料.zip。源码程序须与可信legal_document_workflow_verify.py及legal_document_archive_verify.py在同一目录。对应交付名称为Verify-Contract-Review.py、Verify-Contract-Workflow.py和Verify-Contract-Documents.py，三份均须来自可信交付且版本相符，不运行未知ZIP内的程序。
校验只用标准库，只读ZIP，不解压、不联网、不执行ZIP内代码。PASS只表示字节、所选合同、四步核对及留存操作证据一致，不是电子签名、来源认证或专业批准。
'''


def archive_review_case(workflows, identifier):
    with workflows._lock():
        try:
            envelope = workflows.export_case(identifier)
            payload, row = envelope['payload'], envelope['payload']['case']
            data = row['data']; binding = data.get('binding') or {}
            if (workflows.domain != 'legal' or data['definition']['code'] != CODE
                    or binding.get('domain') != 'legal' or binding.get('kind') != KIND
                    or data['status'] != 'completed' or not row.get('business_check',{}).get('closed_current')):
                raise Conflict('合同审查尚未有效结案，请核对四步和当前定稿后再下载资料。')
            validate_definition(data['definition'])
            if payload['attachments']:
                raise Conflict('审查流程存在无法对应的材料，请保留原件并核对流程。')
            bundle = ArchiveBundle()
            bundle.json('workflow/record.json', envelope, 'workflow-record')
            def read_commands():
                with workflows.store.connect() as db:
                    return [dict(key=item['key'],fingerprint=item['fingerprint'],result=json.loads(item['result']))
                            for item in db.execute("SELECT * FROM commands WHERE json_extract(result,'$.id')=? ORDER BY key",(identifier,))]
            commands = read_commands()
            bundle.json('workflow/commands.json',commands,'retained-workflow-command-proof')
            bundle.guard(read_commands,commands)
            current = safe_id(binding['id']); selected = {current:binding}
            for event in data['history']:
                previous = event.get('previous')
                if event['action'] == 'binding.updated' and previous:
                    if previous.get('domain') != 'legal' or previous.get('kind') != KIND:
                        raise Conflict('曾关联的审查资料归属不一致，请保留历史并重新核对。')
                    selected.setdefault(safe_id(previous['id']),previous)
            if len(selected) > MAX_ARCHIVE_RECORDS:
                raise Conflict('关联审查合同较多，请联系维护人员分包交接。')
            for chosen, value in sorted(selected.items()):
                workflows.business.collect(bundle,value,'current-binding' if chosen==current else 'previous-binding')
            bundle.add('README.md',README.encode('utf-8'),'instructions')
            for output, filename in [('Verify-Contract-Review.py','legal_review_workflow_verify.py'),
                                     ('Verify-Contract-Workflow.py','legal_document_workflow_verify.py'),
                                     ('Verify-Contract-Documents.py','legal_document_archive_verify.py')]:
                bundle.add(output,Path(__file__).with_name(filename).read_bytes(),'trusted-source-verification-tool')
            bundle.guard(lambda:stable_export(workflows.export_case(identifier)),stable_export(envelope))
            native = payload['business_snapshot']['snapshot']['contract']
            raw = bundle.finish(format='function-legal-review-workflow-archive/1',domain='legal',mode=workflows.mode,
                workflow=dict(id=identifier,version=row['version'],status='completed'),
                business=dict(id=current,kind=KIND,version=native['version'],workflow_binding=binding,
                              fingerprint=row['business_check']['fingerprint']),
                scope='review-finalization-current-and-rebound-materials',closed_at_export=True,
                review_current_at_export=True,signature_verified=False,fulfillment_closed_verified=False,
                professional_approval_verified=False,source_authenticity_verified=False)
            from core.legal_review_workflow_verify import verify_bytes
            verify_bytes(raw)
            return raw
        except (Missing,ValueError,KeyError,TypeError,AttributeError,OSError):
            raise Conflict('审查资料暂不完整，请打开原合同核对正文、意见和定稿后重新下载。') from None
