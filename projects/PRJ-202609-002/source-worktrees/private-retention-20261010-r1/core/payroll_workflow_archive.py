"""Closed H10 execution evidence plus the existing complete native payroll ZIP."""
from io import BytesIO
from pathlib import Path
import re

from core.archive_bundle import ArchiveBundle
from core.payroll_workflow_archive_verify import FORMAT, verify
from core.store import Conflict
from people_domain import payroll_archive_verify as native_verifier
from people_domain.payroll_archive import archive_payroll

README = '''# 工资资料办理与核对材料包
包含本条流程的本人核对依据、实际保存工资资料的步骤结果，以及所选工资批次的原生完整材料包（含本批历史准备/更正轮次与直接引用的原件）。不包含其他员工完整档案、无关工资批次或公司全部资料。
只有流程结案且本轮工资准备、独立结算核对、归档和当前来源均有效时出包。流程里的三个步骤实际保存工资台账状态，不执行银行发薪、个税或社保申报，不代替专业审批。
使用可信工作台取得的 Verify-Archive.py 运行 python -I Verify-Archive.py 包路径。标准库程序只读、不解压、不联网；核对外层流程和内层原生工资包的结构、完整性、算术、归属及具名办理结果。不会执行归档包内的任何程序。来源不明包内脚本或哈希本身不建立信任。
资料变化后旧下载不会撤回，再交付前应回工作台重新核对。请仅交给有权接收薪酬资料的人，在安全位置保存。PASS不证明资料真伪、工资资格、批准权限或工资已实际发放。
'''


def standalone_verifier():
    # Build only from this release's trusted source, never from input ZIPs.
    # The native deep verifier remains one canonical implementation; combine
    # it for the offline script instead of maintaining a second wage checker.
    native = Path(native_verifier.__file__).read_text(encoding='utf-8')
    native, separator, _ = native.partition("\nif __name__ == '__main__':")
    if not separator or native.count('def verify(path):') != 1:
        raise Conflict('工资归档核验工具无法组合，请保留资料并检查当前版本。')
    native = re.sub(r'\bFORMAT\b', 'PAYROLL_FORMAT', native)
    native = native.replace('def verify(path):', 'def _native_file_verify(path):')
    wrapper = Path(__file__).with_name('payroll_workflow_archive_verify.py').read_text(encoding='utf-8')
    statement = 'from people_domain.payroll_archive_verify import PayrollIntegrity\n'
    if wrapper.count(statement) != 1:
        raise Conflict('工资流程核验工具版本无法核对。')
    wrapper = wrapper.replace(statement, '')
    program = ('# Trusted standalone composition: original native verifier plus H10 linkage checks.\n'
               + native + '\n\n' + wrapper).encode('utf-8')
    compile(program, 'Verify-Archive.py', 'exec')
    return program


def archive_payroll_case(engine, identifier):
    if engine.domain != 'people' or not engine.business:
        raise Conflict('请从人力工资资料流程下载材料。')
    with engine._lock():
        envelope = engine.export_case(identifier)
        row = envelope['payload']['case']; data = row['data']
        if (data['definition']['code'] != 'H10-PAYROLL' or data['status'] != 'completed'
                or not row.get('business_check', {}).get('closed_current')):
            raise Conflict('工资流程或当前批次尚未有效结案，请先核对后再下载。')
        if engine.unresolved_incidents(identifier):
            raise Conflict('还有工资办理异常未解决，请先保留处理依据并确认解决。')
        policy = row.get('policy_check')
        if policy and (policy['problems'] or policy['stale_steps']):
            raise Conflict('关联制度依据已变化，请重新核对后下载。')
        native = archive_payroll(engine.business.service.payroll, data['binding']['id'])
        bundle = ArchiveBundle()
        bundle.json('workflow/record.json', envelope, 'workflow-record')
        bundle.add('payroll/materials.zip', native, 'native-payroll-materials')
        bundle.add('README.md', README.encode('utf-8'), 'instructions')
        bundle.add('Verify-Archive.py', standalone_verifier(), 'verification-tool')
        snapshot = envelope['payload']['business_snapshot']['snapshot']
        bundle.guard(lambda: engine.export_case(identifier), envelope)
        bundle.guard(lambda: engine.business.export_snapshot(data['binding']), envelope['payload']['business_snapshot'])
        raw = bundle.finish(format=FORMAT, domain='people', mode=engine.mode,
            workflow=dict(id=row['id'], version=row['version'], status='completed'),
            batch=dict(id=data['binding']['id'], version=snapshot['version'], cycle=data['binding']['expected_cycle']),
            closed_at_export=True, payment_verified=False, professional_approval_verified=False,
            scope='single-payroll-workflow-and-selected-native-payroll-materials')
        try:
            verify(BytesIO(raw))
        except (ValueError, OSError) as error:
            raise Conflict('工资流程与原生材料关联无法核对，请保留资料并检查当前办理。') from error
        return raw
