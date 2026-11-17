"""Observe one named native renewal cycle; never perform a renewal business write."""
from copy import deepcopy
from datetime import date, datetime
from decimal import Decimal
from hashlib import sha256
from uuid import UUID

from core.archive_bundle import without_bytes
from core.store import Conflict, Missing, encoded
from core.workflow_models import Definition
from core.workflows import timestamp

CODE = 'B-12-LINKED'
ACTIONS = {key: 'admin.renewal_' + key for key in
           ('record', 'start', 'materials', 'decision', 'result', 'closure')}


def digest(value):
    return sha256(encoded(value).encode('utf-8')).hexdigest()


def linked_definition():
    titles = ['核对指定周期台账', '核对本轮已开始办理', '核对本轮材料与人工确认',
              '核对本人续办或停用决定', '核对独立实际结果凭证', '核对新期限或停用及旧任务关闭']
    instructions = [
        '选择原生期限台账中的具体办理周期，核对该轮旧期限、费用、服务方和负责人；不是泛指当前最新台账。',
        '先在原台账明确开始本轮办理，再返回核对。可以提前办理；站内提醒不代表已通知服务商。',
        '在原台账上传并人工核对本轮准备材料。材料可仍适用，但准备资料不能冒充本轮独立实际结果。',
        '先在原台账具名决定续办或停用并说明原因。本流程不会替你批准，也不重复执行原生决定。',
        '在原台账登记决定后的独立实际结果原件。准备材料、旧结果或相同内容的改名副本不能作为新结果。',
        '核对原台账已登记该轮新期限与费用或实际停用并关闭旧任务；办公订阅停用还须核对全部相关账号已关闭。',
    ]
    keys = list(ACTIONS)
    return Definition(code=CODE, name='续期具体周期全过程核对',
        purpose='对照原生台账指定周期核对材料、本人决定、结果及旧任务关闭；不付款、不通知服务商，不以新周期覆盖旧轮回执。',
        materials=[], steps=[{'key': key, 'title': titles[index], 'instructions': instructions[index],
            'depends_on': [keys[index - 1]] if index else [], 'action': ACTIONS[key],
            'due_days': [1, 2, 4, 6, 9, 10][index]} for index, key in enumerate(keys)])


def linked_templates():
    return [{'domain': 'admin', 'definition': linked_definition().model_dump(mode='json'),
             'status': 'suggested', 'subject_kind': 'renewal'}]


class RenewalWorkflowActions:
    def __init__(self, service):
        self.service, self.lock, self.renewals = service, service.lock, service.renewals

    @staticmethod
    def linked(definition):
        return definition['code'] == CODE or any(step.get('action') in ACTIONS.values()
                                                for step in definition['steps'])

    def validate_definition(self, definition):
        expected = linked_definition().model_dump(mode='json')
        if definition['code'] != CODE or definition['materials']:
            raise ValueError('续期核对须选择原生记录的具体周期，不能以自由文本材料代替事实。')
        steps = {step['key']: step for step in definition['steps']}
        if set(steps) != set(ACTIONS):
            raise ValueError('续期核对须保留台账、开始、材料、本人决定、实际结果和旧任务关闭六步。')
        for standard in expected['steps']:
            current = steps[standard['key']]
            if any(current.get(part) != standard.get(part) for part in
                   ('action', 'when', 'depends_on', 'materials', 'optional', 'action_input')):
                raise ValueError('续期核对的阶段与顺序不能更改；可以调整说明和期限。')

    @staticmethod
    def selection(record_id, cycle_id):
        return 'renew:' + str(UUID(record_id)) + ':' + str(UUID(cycle_id))

    @staticmethod
    def parse_selection(value):
        try:
            prefix, record_id, cycle_id = value.split(':')
            if prefix != 'renew' or str(UUID(record_id)) != record_id or str(UUID(cycle_id)) != cycle_id:
                raise ValueError()
        except (ValueError, TypeError, AttributeError):
            raise Conflict('请选择期限台账中的明确办理周期，不手填台账或周期编号。') from None
        return record_id, cycle_id

    def cycle(self, row, cycle_id):
        data = self.renewals._data(row)
        candidates = []
        if data['pending'] and data['pending']['id'] == cycle_id:
            candidates.append({'number': data['period_no'], 'valid_from': data['valid_from'],
                'valid_until': data['valid_until'], 'fee': data['fee'], 'renewal': data['pending']})
        candidates.extend(period for period in data['periods'] if period['renewal']['id'] == cycle_id)
        if len(candidates) != 1:
            raise Missing('该办理周期不存在或重复，请保留流程历史并检查原台账。')
        return deepcopy(candidates[0])

    def subjects(self):
        choices = []
        for row in self.service.admin.list('renewal'):
            if row['data'].get('renewal_schema') != 1:
                continue
            data = row['data']
            identifiers = [period['renewal']['id'] for period in data['periods']]
            if data['pending']:
                identifiers.append(data['pending']['id'])
            for identifier in identifiers:
                context = self.cycle(row, identifier)
                status = context['renewal']['status']
                choices.append({'id': self.selection(row['id'], identifier), 'record_id': row['id'],
                    'cycle_id': identifier, 'period_no': context['number'], 'version': row['version'],
                    'kind': 'renewal', 'label': data['title'] + ' · 第' + str(context['number']) + '轮',
                    'code': data['code'], 'status': status,
                    'status_label': {'preparing': '准备材料中', 'ready': '待本人决定',
                        'awaiting-result': '待实际结果', 'closed': '该轮已办结'}.get(status, '待核对')})
        return choices

    def binding(self, row, cycle_id):
        context = self.cycle(row, cycle_id)
        return {'domain': 'admin', 'kind': 'renewal', 'id': row['id'], 'cycle_id': cycle_id,
            'period_no': context['number'], 'version': row['version'], 'label': row['data']['title'],
            'code': row['data']['code']}

    @staticmethod
    def validate_binding(binding):
        if (binding.get('domain') != 'admin' or binding.get('kind') != 'renewal'
                or not binding.get('cycle_id') or not isinstance(binding.get('period_no'), int)):
            raise Conflict('请选择原生续期台账中的具体办理周期；台账编号本身不能代表本轮。')

    def source(self, binding, db):
        self.validate_binding(binding)
        row = self.renewals._record(binding['id'], db)
        context = self.cycle(row, binding['cycle_id'])
        if context['number'] != binding['period_no']:
            raise Conflict('所选周期编号已与台账不一致，请保留历史并重新核对。')
        return row, context

    def stage(self, action, row, context, db):
        data, cycle = row['data'], context['renewal']
        basis = {'renewal_id': row['id'], 'cycle_id': cycle['id'], 'period_no': context['number'],
                 'record': {key: data[key] for key in ('code', 'category', 'title', 'provider', 'owner')},
                 'old_term': {key: context[key] for key in ('valid_from', 'valid_until', 'fee')}}
        if action == ACTIONS['record']:
            if any(not isinstance(value, str) or not value.strip() for value in basis['record'].values()):
                raise Conflict('台账资料不完整，请核对类别、服务方和负责人。')
            if (date.fromisoformat(context['valid_from']) > date.fromisoformat(context['valid_until'])
                    or not Decimal(context['fee']).is_finite() or Decimal(context['fee']) < 0):
                raise Conflict('本轮旧期限或费用不符合记录，请核对原台账。')
            return basis
        started = datetime.fromisoformat(cycle['started_at'])
        if not cycle['started_by'] or not cycle['note']:
            raise Conflict('请在原台账明确开始本轮办理，再返回核对。')
        self.renewals.cycle_order(row['id'], cycle, db, through='start')
        basis['start'] = {key: cycle[key] for key in ('started_by', 'started_at', 'note')}
        if action == ACTIONS['start']:
            return basis
        check = cycle.get('material_check')
        if not cycle['materials'] or not check or check['action'] != 'materials-confirmed' or check not in data['history']:
            raise Conflict('请先在原台账上传并人工确认本轮准备材料。')
        checked_at = datetime.fromisoformat(check['at'])
        materials = [self.renewals.files.read(row['id'], ref, db)[0] for ref in cycle['materials']]
        order = self.renewals.cycle_order(row['id'], cycle, db, through='materials', refs=cycle['materials'])
        if (len({meta['id'] for meta in materials}) != len(materials)
                or any(not order['stages']['start']['seq'] < order['originals'][meta['id']]['created_seq']
                       < order['originals'][meta['id']]['uploaded_seq'] < order['stages']['materials']['seq']
                       for meta in materials)):
            raise Conflict('准备材料未处于该轮开始与人工核对之间，请检查原台账。')
        basis.update(materials=materials, material_check=deepcopy(check))
        if action == ACTIONS['materials']:
            return basis
        decision = cycle.get('decision')
        if (not decision or decision['action'] != 'decision' or decision.get('value') not in {'renew', 'stop'}
                or not decision.get('actor') or not decision.get('reason') or decision not in data['history']
                or datetime.fromisoformat(decision['at']).tzinfo is None):
            raise Conflict('请先在原台账由本人明确决定续办或停用并留存原因。')
        self.renewals.cycle_order(row['id'], cycle, db, through='decision')
        basis['decision'] = deepcopy(decision)
        if action == ACTIONS['decision']:
            return basis
        result = cycle.get('result')
        branch = decision['value']
        if (cycle['status'] != 'closed' or not result or result['action'] != ('renewed' if branch == 'renew' else 'stopped')
                or not result.get('result_reference') or not result.get('actor') or result not in data['history']
                or datetime.fromisoformat(result['at']).tzinfo is None):
            raise Conflict('请先在原台账登记该轮独立实际结果，决定本身不能替代续办或停用。')
        refs = self.renewals._result_refs(row['id'], cycle, [UUID(ref) for ref in result['evidence_ids']], db)
        result_materials = [self.renewals.files.read(row['id'], ref, db)[0] for ref in refs]
        order = self.renewals.cycle_order(row['id'], cycle, db, through='result', refs=refs)
        if any(not order['stages']['decision']['seq'] < order['originals'][meta['id']]['created_seq']
               < order['originals'][meta['id']]['uploaded_seq'] < order['stages']['result']['seq']
               for meta in result_materials):
            raise Conflict('结果凭证上传时间晚于该轮结果登记，请核对原台账。')
        basis.update(result=deepcopy(result), result_originals=result_materials)
        if action == ACTIONS['result']:
            return basis
        if action != ACTIONS['closure']:
            raise Conflict('这项续期核对动作不受支持，请核对流程模板。')
        if data['pending'] and data['pending']['id'] == cycle['id']:
            raise Conflict('该轮原生任务尚未关闭，请先核对实际结果。')
        if branch == 'renew':
            new_term = {'valid_from': result['new_from'], 'valid_until': result['new_until'], 'fee': result['fee']}
            if (date.fromisoformat(result['new_from']) > date.fromisoformat(result['new_until'])
                    or date.fromisoformat(result['new_until']) <= date.fromisoformat(context['valid_until'])
                    or not Decimal(result['fee']).is_finite() or Decimal(result['fee']) < 0):
                raise Conflict('该轮新期限或费用不符合续办结果，请核对原台账。')
            next_period = next((period for period in data['periods'] if period['number'] == context['number'] + 1), None)
            if next_period is None:
                if data['period_no'] != context['number'] + 1:
                    raise Conflict('该轮续办后的期限记录缺失，请检查原台账。')
                next_period = data
            if data['category'] == 'subscription' and data.get('subscription_changes'):
                next_period = self.renewals.subscription_changes.period_before_changes(row, next_period, db)
            if any(next_period[key] != new_term[key] for key in new_term):
                raise Conflict('该轮续办结果与后续期限登记不一致，请核对原台账。')
            basis['closure'] = {'status': 'renewed', 'new_term': new_term, 'old_task_closed': True}
        else:
            if (data['status'] != 'stopped' or data['pending'] is not None
                    or date.fromisoformat(result['stopped_on']) > self.service.today()
                    or any(item['status'] in {'requested', 'active'} for item in data.get('accounts', []))):
                raise Conflict('该轮停用或相关办公账号尚未实际关闭，请返回原台账核对。')
            basis['closure'] = {'status': 'stopped', 'stopped_on': result['stopped_on'],
                                'old_task_closed': True, 'open_accounts': 0}
        return basis

    @staticmethod
    def problem(exc):
        return str(exc) if isinstance(exc, Conflict) else '指定周期的资料暂不能核对，请保留历史并检查原台账与原件。'

    def inspect_case(self, data):
        if not self.linked(data['definition']):
            return None
        binding = data.get('binding')
        with self.lock, self.service.admin.connect() as db:
            try:
                if not binding:
                    raise Conflict('请先选择原台账中的明确办理周期。')
                row, context = self.source(binding, db)
            except (Conflict, Missing, ValueError, KeyError, TypeError) as exc:
                problem = self.problem(exc)
                return {'subject': None, 'fingerprint': digest([binding, problem]),
                    'stages': {step['key']: {'fingerprint': None, 'snapshot': None, 'problems': [problem]}
                               for step in data['definition']['steps']},
                    'stale_steps': [key for key, item in data['steps'].items() if item['status'] != 'pending'],
                    'closed_current': False, 'problems': [problem]}
            stages, stale = {}, set()
            for step in data['definition']['steps']:
                try:
                    snapshot = self.stage(step['action'], row, context, db)
                    state = {'fingerprint': digest(snapshot), 'snapshot': snapshot, 'problems': []}
                except (Conflict, Missing, ValueError, KeyError, TypeError, ArithmeticError) as exc:
                    state = {'fingerprint': None, 'snapshot': None, 'problems': [self.problem(exc)]}
                stages[step['key']] = state
                old = data['steps'][step['key']]
                if old['status'] != 'pending':
                    receipt = (old.get('result') or {}).get('business', {})
                    if (receipt.get('id') != row['id'] or receipt.get('cycle_id') != binding['cycle_id']
                            or receipt.get('action') != step['action'] or receipt.get('observational') is not True
                            or state['problems'] or receipt.get('fingerprint') != state['fingerprint']
                            or receipt.get('snapshot') != state['snapshot']):
                        stale.add(step['key'])
        while True:
            children = {step['key'] for step in data['definition']['steps'] if stale.intersection(step['depends_on'])}
            if children <= stale:
                break
            stale.update(children)
        subject = {'id': row['id'], 'kind': 'renewal', 'label': row['data']['title'], 'code': row['data']['code'],
            'category': row['data']['category'], 'cycle_id': binding['cycle_id'], 'period_no': context['number'],
            'status': context['renewal']['status'], 'decision': (context['renewal'].get('decision') or {}).get('value'),
            'old_term': {key: context[key] for key in ('valid_from', 'valid_until', 'fee')}}
        return {'subject': subject, 'fingerprint': digest([row['id'], row['version'], binding['cycle_id'], stages]),
            'stages': stages, 'stale_steps': sorted(stale), 'problems': [],
            'closed_current': data['status'] == 'completed' and not stale
                and all(data['steps'][key]['status'] == 'done' and not stages[key]['problems'] for key in ACTIONS)}

    def execute(self, binding, step, actor):
        with self.lock, self.service.admin.connect() as db:
            row, context = self.source(binding, db)
            snapshot = self.stage(step['action'], row, context, db)
        return {'domain': 'admin', 'id': row['id'], 'cycle_id': binding['cycle_id'], 'version': row['version'],
            'action': step['action'], 'status': context['renewal']['status'], 'actor': actor, 'at': timestamp(),
            'observational': True, 'fingerprint': digest(snapshot), 'snapshot': deepcopy(snapshot)}

    def verify(self, binding):
        with self.lock, self.service.admin.connect() as db:
            row, context = self.source(binding, db)
            self.stage(ACTIONS['closure'], row, context, db)
            return row

    def export_snapshot(self, binding):
        from core.renewal_workflow_archive import capture_source
        with self.lock, self.service.admin.connect() as db:
            _, source, originals = capture_source(self, binding, db)
            return {'kind': 'renewal', 'snapshot': {'cycle': source, 'originals': originals}, 'exported_at': timestamp()}
