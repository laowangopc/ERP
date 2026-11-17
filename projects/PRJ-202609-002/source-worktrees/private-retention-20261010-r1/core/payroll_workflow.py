"""H10 approved native payroll transitions in the workflow's SQLite transaction.

No employee, amount, original or write argument is supplied by a model. The
owner's existing proposal/approval/execution protocol remains the sole writer.
"""
from contextlib import contextmanager
from hashlib import sha256
import sqlite3
from uuid import UUID

from core.offboarding_settlement import PeopleReads
from core.payroll_summary import _database
from core.people_lifecycle_workflow import PeopleLifecycleActions
from core.store import Conflict, Missing, encoded
from core.workflow_models import Definition
from core.workflows import timestamp
from people_domain.payroll import SourceCommand

CODE = 'H10-PAYROLL'
STEPS = ('prepare', 'reconcile', 'archive')
ACTIONS = {key: 'people.payroll_' + key for key in STEPS}
STATES = {'prepare': ('draft', 'prepared'), 'reconcile': ('prepared', 'reconciled'),
          'archive': ('reconciled', 'archived')}


def digest(value):
    return sha256(encoded(value).encode('utf-8')).hexdigest()


def linked_definition():
    return Definition(code=CODE, name='工资资料准备与结算核对',
        purpose='本人批准后，保存所选工资批次的准备、独立结算表核对与归档结果。金额及实际依据仍在工资资料页填写；不计算工资规则、不执行发薪或申报。',
        materials=[], steps=[dict(key=key, title=title, action=ACTIONS[key],
            instructions=instruction, depends_on=[STEPS[i-1]] if i else [], due_days=(i+1)*3)
            for i, (key, title, instruction) in enumerate((
                ('prepare', '确认工资准备资料', '先在工资资料页核对本轮员工、人事参考事项、收入扣款明细与原件。本人批准后保存准备轮次，不发薪。'),
                ('reconcile', '确认独立结算表核对', '准备完成后，在工资资料页补齐独立结算表。来源和金额相符后，由本人批准保存核对结果。'),
                ('archive', '保存本批核对资料', '确认独立结算表已经核对且来源未变化，由本人批准保存本轮资料；不表示工资已发或专业审批通过。'),
            ))])


def linked_templates():
    return [dict(domain='people', definition=linked_definition().model_dump(mode='json'),
                 status='suggested', subject_kind='people_payroll')]


class PeoplePayrollActions(PeopleLifecycleActions):
    transactional_inspection = True

    @staticmethod
    def payroll_linked(definition):
        return definition['code'] == CODE or any(s.get('action') in ACTIONS.values() for s in definition['steps'])

    def validate_definition(self, definition):
        if not self.payroll_linked(definition):
            return super().validate_definition(definition)
        expected = linked_definition().model_dump(mode='json')
        steps = {s['key']: s for s in definition['steps']}
        if definition['code'] != CODE or definition['materials'] or set(steps) != set(STEPS):
            raise ValueError('工资流程须保留准备、独立结算核对和归档三步；金额与原件请在工资资料页填写。')
        for standard in expected['steps']:
            actual = steps[standard['key']]
            if any(actual.get(k) != standard.get(k) for k in
                   ('action', 'depends_on', 'materials', 'optional', 'when', 'action_input')):
                raise ValueError('工资流程的顺序、必办步骤和业务动作不能改变；可以调整说明和期限。')

    def validate_binding(self, definition, binding):
        if self.payroll_linked(definition):
            if binding.get('domain') != 'people' or binding.get('kind') != 'people_payroll':
                raise Conflict('请选择实际工资资料批次，不能使用员工或其他人力事项代替。')
        elif binding.get('kind') == 'people_payroll':
            raise Conflict('工资批次只能关联工资资料流程，不能代替员工入职、离职或任职事项。')
        else:
            return super().validate_binding(definition, binding)

    @contextmanager
    def reader(self, db=None):
        if db is not None:
            participant = self.participant(db, 'people')
            yield PeopleReads(db, participant.alias)
            return
        path, identity = _database(self.service.people)
        connection = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=10)
        try:
            connection.row_factory = sqlite3.Row
            connection.execute('PRAGMA query_only=ON'); connection.execute('BEGIN')
            expected = 'people' + (':production' if self.service.people.mode == 'production' else '')
            if [r[0] for r in connection.execute('SELECT domain FROM identity')] != [expected]:
                raise Conflict('人力资料类型无法核对，请检查工作区后重试。')
            yield connection
            if _database(self.service.people) != (path, identity):
                raise Conflict('工资资料位置发生变化，请检查部署后重试。')
        finally:
            connection.close()

    def subjects(self, domain):
        values = super().subjects(domain)
        if domain != 'people':
            return values
        with self.lock, self.reader() as db:
            for raw in db.execute("SELECT * FROM records WHERE kind='payroll_preparation' ORDER BY rowid DESC"):
                row = self.service.people.row(raw)
                self.service.payroll.validate_data(row)
                if row['data']['status'] == 'draft':
                    values.append(dict(id='payroll:' + row['id'], kind='people_payroll', version=row['version'],
                        label=row['data']['period'] + ' · 工资资料', code=row['data']['code'],
                        status='draft', status_label='待确认准备资料'))
        return values

    def binding(self, db, domain, subject_id):
        if not isinstance(subject_id, str) or not subject_id.startswith('payroll:'):
            return super().binding(db, domain, subject_id)
        try:
            identifier = subject_id.removeprefix('payroll:')
            if domain != 'people' or str(UUID(identifier)) != identifier:
                raise ValueError()
        except (TypeError, ValueError, AttributeError):
            raise Conflict('请选择本职能实际工资资料批次。') from None
        participant = self.participant(db, 'people')
        row = participant.get(identifier)
        self.service.payroll.get_kind(row); self.service.payroll.validate_data(row)
        if row['data']['status'] != 'draft':
            raise Conflict('请选择尚在准备的工资批次；已确认结果不能用新流程重新执行。')
        return dict(domain='people', kind='people_payroll', id=identifier, selection=subject_id,
            version=row['version'], expected_cycle=len(row['data']['cycles']) + 1,
            label=row['data']['period'] + ' · 工资资料', code=row['data']['code'])

    def native_payroll(self, binding, db):
        if (binding.get('domain') != 'people' or binding.get('kind') != 'people_payroll'
                or type(binding.get('expected_cycle')) is not int or not 1 <= binding['expected_cycle'] <= 20):
            raise Conflict('工资资料关联无法核对，请从原批次重新选择。')
        row = self.service.payroll.get(binding['id'], db)
        if row['data']['currency'] != 'CNY':
            raise Conflict('工资资料币种无法核对，请检查原批次。')
        check = self.service.payroll.inspect(row, db)
        return row, check

    @staticmethod
    def source_fingerprint(row, check):
        return digest({'record': row, 'current_check': check})

    def basis(self, binding, row, check, key):
        data = row['data']; number = binding['expected_cycle']
        if (len(data['cycles']) != number or data['status'] not in {'prepared', 'reconciled', 'archived'}
                or check['problems'] or check['source_stale']):
            raise Conflict('本轮准备结果或来源已变化，请回原工资批次核对；需要更正时另建纠正事项。')
        cycle = data['cycles'][number - 1]
        if cycle['number'] != number or cycle['reopened']:
            raise Conflict('原工资轮次已经重新打开，不能继续使用旧的办理结果。')
        result = dict(batch_id=row['id'], cycle=number, sources=digest(cycle['sources']),
            employees=digest(cycle['employees']), time_items=digest(cycle['time_items']),
            totals=digest(cycle['totals']), prepared=digest(cycle['prepared']))
        if key in {'reconcile', 'archive'}:
            if data['status'] not in {'reconciled', 'archived'} or not cycle['reconciled'] or check['differences']:
                raise Conflict('本轮独立结算表尚未有效核对，请先处理来源、原件与差异。')
            result.update(statements=digest(cycle['statements']), reconciled=digest(cycle['reconciled']))
        if key == 'archive':
            if data['status'] != 'archived' or not cycle['archived']:
                raise Conflict('本轮工资核对资料尚未归档。')
            result['archived'] = digest(cycle['archived'])
        return result

    def inspect_case(self, data, db=None):
        if not self.payroll_linked(data['definition']):
            return super().inspect_case(data)
        binding = data.get('binding'); stages = {}; stale = set()
        try:
            self.validate_definition(data['definition'])
            self.validate_binding(data['definition'], binding or {})
            with self.lock, self.reader(db) as native_db:
                row, check = self.native_payroll(binding, native_db)
                fingerprint = self.source_fingerprint(row, check)
                for key in STEPS:
                    saved = data['steps'][key]
                    problems = []
                    proof = (saved.get('result') or {}).get('business')
                    snapshot = None
                    if saved['status'] == 'done':
                        try:
                            snapshot = self.basis(binding, row, check, key)
                            if (not proof or proof.get('executed_native') is not True
                                    or proof.get('id') != binding['id'] or proof.get('action') != ACTIONS[key]
                                    or proof.get('snapshot') != snapshot or proof.get('fingerprint') != digest(snapshot)
                                    or proof.get('actor') != saved['result']['actor']):
                                raise Conflict('工资步骤与原生办理结果不一致，请保留记录并核对。')
                        except (Conflict, Missing, KeyError, TypeError, ValueError):
                            stale.add(key); problems.append('原工资办理结果或依据已变化，请回原批次核对并建立纠正事项。')
                    else:
                        initial = STATES[key][0]
                        correct_cycle = (len(row['data']['cycles']) + (1 if key == 'prepare' else 0)) == binding['expected_cycle']
                        if row['data']['status'] != initial or not correct_cycle or not check['can_' + key]:
                            problems.append({'prepare': '请先在工资资料页补齐人员、人事事项、金额和原件核对。',
                                'reconcile': '请先确认准备资料，并在工资资料页补齐独立结算表、处理来源与差异。',
                                'archive': '请先完成独立结算表核对，并确认来源和原件未变化。'}[key])
                    stages[key] = dict(fingerprint=digest(snapshot) if snapshot else None,
                                       snapshot=snapshot, problems=problems)
                for index, key in enumerate(STEPS):
                    if key in stale:
                        stale.update(STEPS[index:])
                current = not stale
                return dict(subject=dict(id=row['id'], kind='people_payroll', label=binding['label'], code=binding['code']),
                    fingerprint=fingerprint, stages=stages, stale_steps=sorted(stale), problems=[], current=current,
                    closed_current=data['status'] == 'completed' and current and row['data']['status'] == 'archived'
                        and all(data['steps'][key]['status'] == 'done' for key in STEPS))
        except (Conflict, Missing, KeyError, TypeError, ValueError, sqlite3.Error, OSError):
            problem = '本批工资资料或关联依据暂不能核对，请打开原工资批次检查后重试。'
            return dict(subject=None, fingerprint=digest([binding, problem]),
                stages={key: dict(fingerprint=None, snapshot=None, problems=[problem]) for key in STEPS},
                stale_steps=[key for key, value in data['steps'].items() if value['status'] != 'pending'],
                problems=[problem], current=False, closed_current=False)

    def execute(self, db, domain, binding, step, materials, case_id, step_key, actor, note):
        if step.get('action') not in ACTIONS.values():
            return super().execute(db, domain, binding, step, materials, case_id, step_key, actor, note)
        if domain != 'people' or step_key not in STEPS or step['action'] != ACTIONS[step_key]:
            raise Conflict('工资步骤与所选资料不一致，请重新核对。')
        if len(note) > 500:
            raise Conflict('工资步骤的办理说明请控制在500字以内；不缩减或改写你的批准内容。')
        participant = self.participant(db, 'people')
        native_db = PeopleReads(db, participant.alias)
        before, check = self.native_payroll(binding, native_db)
        correct_cycle = len(before['data']['cycles']) + (1 if step_key == 'prepare' else 0) == binding['expected_cycle']
        if not correct_cycle:
            raise Conflict('本批更正轮次已经变化，不能使用旧流程继续办理。')
        body = SourceCommand(key='workflow-payroll-' + case_id + '-' + step_key, version=before['version'],
            source_fingerprint=check['current_sources']['fingerprint'], note=note, confirmed=True)
        after_data = self.service.payroll.transition_data(before, native_db, body, actor, step_key)
        after = participant.change(before, after_data, 'payroll.' + step_key)
        after_check = self.service.payroll.inspect(after, native_db)
        snapshot = self.basis(binding, after, after_check, step_key)
        return dict(domain='people', id=after['id'], version=after['version'], action=step['action'],
            actor=actor, at=timestamp(), executed_native=True, payment_verified=False,
            professional_approval_verified=False, snapshot=snapshot, fingerprint=digest(snapshot),
            before_source=self.source_fingerprint(before, check), after_source=self.source_fingerprint(after, after_check))

    def validate_transaction_result(self, db, before, after, data, step, receipt):
        if (not self.payroll_linked(data['definition']) or receipt.get('executed_native') is not True
                or step.get('action') not in ACTIONS.values() or receipt.get('action') != step['action']
                or receipt.get('before_source') != before['fingerprint']
                or receipt.get('after_source') != after['fingerprint'] or after['problems'] or after['stale_steps']):
            raise Conflict('工资资料与本次保存结果无法一致核对，本次办理未保存，请刷新后重试。')
        with self.reader(db) as native_db:
            row, check = self.native_payroll(data['binding'], native_db)
            key = step['key']
            snapshot = self.basis(data['binding'], row, check, key)
            if (receipt['id'] != row['id'] or receipt['version'] != row['version']
                    or self.source_fingerprint(row, check) != receipt['after_source']
                    or receipt['snapshot'] != snapshot or receipt['fingerprint'] != digest(snapshot)):
                raise Conflict('工资原生保存结果已经变化，本次办理未保存，请刷新核对。')

    def verify(self, db, domain, binding):
        if binding.get('kind') != 'people_payroll':
            return super().verify(db, domain, binding)
        if domain != 'people':
            raise Conflict('工资批次不属于当前职能。')
        with self.reader(db) as native_db:
            row, check = self.native_payroll(binding, native_db)
            self.basis(binding, row, check, 'archive')
            return row

    def export_snapshot(self, binding):
        if binding.get('kind') != 'people_payroll':
            return super().export_snapshot(binding)
        with self.lock, self.reader() as db:
            row, check = self.native_payroll(binding, db)
            return dict(kind='people_payroll', snapshot=dict(id=row['id'], version=row['version'],
                status=row['data']['status'], cycle=binding['expected_cycle'],
                fingerprint=self.source_fingerprint(row, check)))
