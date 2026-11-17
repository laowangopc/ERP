"""Domain-owned, explicitly confirmed workflow actions; no external account actions."""
from datetime import date, datetime, timezone
from copy import deepcopy
from core.attached_store import AttachedStore
from core.store import Conflict, Missing, Store
from people_domain import transitions
from people_domain.assets import ADMIN_KINDS
from people_domain.employee_confirmations import retain_employee_confirmation


class PeopleWorkflowActions:
    def __init__(self, service):
        self.service, self.lock = service, service.lock

    def participant(self, db, domain):
        if domain not in {'people', 'admin'}:
            raise ValueError('此职能不支持关联人事或行政台账。')
        return AttachedStore(db, getattr(self.service, domain))

    def subjects(self, domain):
        if domain not in {'people', 'admin'}:
            return []
        with self.lock:
            return [{'id': row['id'], 'version': row['version'], 'kind': row['kind'],
                     'label': row['data'].get('name') or row['data'].get('title'),
                     'code': row['data']['code'], 'status': row['data']['status']}
                    for row in (self.service.people.list('employee') if domain == 'people' else self.service.admin_records())]

    def eligible_people(self):
        with self.lock:
            return [{'id': row['id'], 'label': row['data']['name'], 'code': row['data']['code']}
                    for row in self.service.people.list('employee') if row['data']['status'] == 'active']

    def binding(self, db, domain, subject_id):
        row = self.participant(db, domain).get(subject_id)
        if domain == 'people' and row['kind'] != 'employee':
            raise Missing('未找到员工，请先建立员工记录。')
        if domain == 'admin' and row['kind'] not in ADMIN_KINDS:
            raise Missing('未找到行政事项，请从台账选择。')
        return {'domain': domain, 'id': row['id'], 'version': row['version'],
                'label': row['data'].get('name') or row['data'].get('title'), 'code': row['data']['code']}

    def verify(self, db, domain, binding):
        if binding['domain'] != domain:
            raise Conflict('办理对象所属职能不一致，请重新核对。')
        row = self.participant(db, domain).get(binding['id'])
        if row['version'] != binding['version']:
            raise Conflict('关联台账已被更新，请重新核对办理对象。已执行的结果请通过后续事项纠正。')
        return row

    def execute(self, db, domain, binding, step, materials, case_id, step_key, actor, note):
        name = step['action']
        if not name.startswith(domain + '.'):
            raise ValueError('不能跨职能直接执行此动作。')
        row = self.verify(db, domain, binding)
        before = deepcopy(row) if domain == 'people' else None
        action = name.split('.', 1)[1]
        value = materials.get(step.get('action_input'), '')
        if domain == 'people':
            if action in {'documents', 'activate', 'archive_files', 'finish'}:
                self.service.materials.guard(row,
                    'onboarding' if action in {'documents', 'activate'} else 'offboarding', db,
                    alias=self.participant(db, 'people').alias)
            if action == 'labor_review' and self.service.labor_contracts is None:
                raise Conflict('当前工作区未连接劳动合同台账，不能完成这项核对。')
            review = None
            if action in {'labor_review', 'activate', 'finish'} and self.service.labor_contracts is not None:
                if action == 'labor_review' and row['data']['status'] not in {'onboarding', 'offboarding'}:
                    raise Conflict('请先核对员工所处的入职或离职阶段。')
                stage = (row['data']['status'] if action == 'labor_review' else
                         'onboarding' if action == 'activate' else 'offboarding')
                review = self.service.labor_assessment(row['id'], stage, db,
                    alias=self.participant(db, 'people').alias)
                if action == 'labor_review':
                    at = datetime.now(timezone.utc).isoformat()
                    receipt = {'domain': domain, 'id': row['id'], 'version': row['version'],
                            'action': name, 'status': row['data']['status'], 'actor': actor,
                            'at': at, 'observational': True, 'assessment': review,
                            'fingerprint': review['fingerprint']}
                    return retain_employee_confirmation(self, db, binding, before, receipt,
                        case_id, step_key, actor, note, value, step, materials)
                case = Store.row(db.execute('SELECT * FROM records WHERE id=?', (case_id,)).fetchone())
                if case['kind'] != 'workflow_case':
                    raise Missing('办理记录不存在，请刷新后重试。')
                receipts = [(step.get('result') or {}).get('business') for step in case['data']['steps'].values()]
                previous = next((receipt for receipt in reversed(receipts) if receipt and
                                 receipt.get('action') == 'people.labor_review'), None)
                if previous and previous.get('fingerprint') != review['fingerprint']:
                    raise Conflict('劳动合同依据在本次流程核对后已变化，请退回合同核对步骤重新确认。')
            outstanding = 0
            accounts = 0
            if action in {'close_accounts', 'finish'}:
                admin = self.participant(db, 'admin')
                accounts = db.execute(f"SELECT COUNT(*) FROM {admin.alias}.records AS r, json_each(r.data,'$.accounts') AS a "
                    "WHERE r.kind='renewal' AND json_extract(r.data,'$.category')='subscription' "
                    "AND json_extract(a.value,'$.employee_id')=? "
                    "AND json_extract(a.value,'$.status') IN ('requested','active')", (row['id'],)).fetchone()[0]
            if action == 'finish':
                if self.service.offboarding_expenses is None:
                    raise Conflict('当前工作区未连接员工报销，请检查财务台账后再办结离职。')
                expenses = self.service.offboarding_expenses.guard(row, db)
                if self.service.offboarding_settlement is None:
                    raise Conflict('当前工作区未连接员工结算，请核对部署后再办理。')
                settlement = self.service.offboarding_settlement.guard(row, db)
                assets = self.participant(db, 'admin')
                outstanding = db.execute(f"SELECT COUNT(*) FROM {assets.alias}.records WHERE kind='asset' AND json_extract(data,'$.status') IN ('loaned','repair','lost') AND json_extract(data,'$.employee_id')=?", (row['id'],)).fetchone()[0]
            data = transitions.employee(row['data'], action, note,
                end=date.fromisoformat(value) if action == 'depart' and value else None,
                outstanding=outstanding, accounts=accounts)
            if review:
                data['labor_review'] = {**review, 'case_id': case_id, 'step': step_key,
                                        'actor': actor, 'note': note, 'via': 'linked-sop'}
            if action == 'finish':
                data['offboarding_expense_review'] = {'assessment': expenses, 'case_id': case_id,
                    'step': step_key, 'actor': actor, 'note': note, 'via': 'linked-sop'}
                data['offboarding_settlement_review'] = {'assessment': settlement, 'case_id': case_id,
                    'step': step_key, 'actor': actor, 'note': note, 'via': 'linked-sop'}
        else:
            eligible = False
            if action == 'loan':
                # Eligibility only; no HR documents are copied into the admin workflow.
                person = self.participant(db, 'people').get(value)
                eligible = person['kind'] == 'employee' and person['data']['status'] == 'active'
            data = transitions.admin(row, action, note, employee_id=value, eligible=eligible, occurred_on=self.service.today(), actor=actor)
        at = datetime.now(timezone.utc).isoformat()
        data = {**data, 'workflow_history': [*data.get('workflow_history', []),
            {'case_id': case_id, 'step': step_key, 'action': name, 'actor': actor, 'at': at, 'note': note}]}
        updated = self.participant(db, domain).change(row, data, 'workflow.' + action)
        receipt = {'domain': domain, 'id': row['id'], 'version': updated['version'],
                'action': name, 'status': data['status'], 'actor': actor, 'at': at}
        return (retain_employee_confirmation(self, db, binding, before, receipt,
            case_id, step_key, actor, note, value, step, materials) if domain == 'people' else receipt)
