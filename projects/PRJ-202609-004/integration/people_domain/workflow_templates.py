"""Opt-in reference templates which really update existing domain records."""
from core.workflow_models import Definition


def linked_templates(domain):
    def make(code, name, fields, steps):
        definitions = []
        for i, (key, title, action, materials, parameter) in enumerate(steps):
            definitions.append({'key': key, 'title': title, 'instructions': title + '，核对实际凭据后确认。',
                'action': action, 'action_input': parameter, 'materials': materials,
                'depends_on': [steps[i-1][0]] if i else [], 'due_days': (i+1)*3})
        return {'domain': domain, 'status': 'suggested', 'definition': Definition(code=code, name=name,
            purpose='选择已有台账对象，上传办理原件；明确确认后更新该对象，不代办外部账号、签约或付款。',
            materials=[{'key': k, 'label': label, 'kind': kind} for k, label, kind in fields],
            steps=definitions).model_dump(mode='json')}
    if domain == 'people':
        return [make('B-07-LINKED', '员工入职与台账联动',
            [('original', '入职核验材料', 'file'), ('contract', '合同签收及入职安排', 'file'), ('accounts', '账号与物品办理凭据', 'file')], [
                ('documents', '核对入职资料', 'people.documents', ['original'], None),
                ('arrangements', '确认合同及入职安排', 'people.arrangements', ['contract'], None),
                ('accounts', '确认账号与物品办理', 'people.accounts', ['accounts'], None),
                ('labor_review', '核对已签劳动合同或记录缺件例外', 'people.labor_review', [], None),
                ('activate', '更新员工为在职', 'people.activate', ['original', 'contract', 'accounts'], None)]),
            make('B-09-LINKED', '员工离职与台账联动',
                [('end', '离职日期', 'date'), ('handover', '工作交接凭据', 'file'), ('accounts', '账号关闭凭据', 'file'), ('archive', '资料归档与未结事项核对凭据', 'file')], [
                    ('depart', '登记离职办理', 'people.depart', ['end'], 'end'),
                    ('handover', '确认工作交接', 'people.handover', ['handover'], None),
                    ('accounts', '确认账号关闭', 'people.close_accounts', ['accounts'], None),
                    ('archive', '确认资料归档及未结事项', 'people.archive_files', ['archive'], None),
                    ('labor_review', '核对劳动合同终止结果或缺件例外', 'people.labor_review', [], None),
                    ('finish', '检查未还物品并办结离职', 'people.finish', ['handover', 'accounts', 'archive'], None)])]
    if domain == 'admin':
        return [make('B-11-LOAN', '资产领用与台账联动',
                    [('employee', '领用员工记录编号', 'text'), ('original', '资产交接凭据', 'file')], [
                    ('check', '核对实物和交接凭据', 'record', ['original'], None),
                    ('loan', '核验在职资格并登记领用', 'admin.loan', ['employee', 'original'], 'employee')]),
                make('B-11-RETURN', '资产归还与台账联动', [('original', '归还验收凭据', 'file')], [
                    ('check', '核对归还实物', 'record', ['original'], None),
                    ('return', '登记资产归还', 'admin.return', ['original'], None)])]
    return []
