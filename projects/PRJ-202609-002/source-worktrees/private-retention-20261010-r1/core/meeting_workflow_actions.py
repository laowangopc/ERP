"""Observe six native meeting stages without writing any meeting business facts."""
from copy import deepcopy
from datetime import date
from hashlib import sha256

from core.archive_bundle import without_bytes
from core.store import Conflict, Missing, encoded
from core.workflow_models import Definition
from core.workflows import timestamp

CODE = 'B-13-LINKED'
ACTIONS = {
    'record': 'admin.meeting_record',
    'minutes': 'admin.meeting_minutes',
    'decisions': 'admin.meeting_decisions',
    'progress': 'admin.meeting_progress',
    'acceptance': 'admin.meeting_acceptance',
    'archive': 'admin.meeting_archive',
}


def digest(value):
    return sha256(encoded(value).encode('utf-8')).hexdigest()


def linked_definition():
    titles = ['核对会议记录', '核对本版纪要与原件', '核对逐项责任和期限',
              '核对每项本轮进展', '核对每项本轮验收与结果凭据', '核对实际会议归档']
    instructions = [
        '先在会议决议台账记录会议日期、主持人和议题；本流程不会替你建立或确认会议。',
        '先在原会议上传实际纪要原件并确认。更正纪要后须返回重新核对，旧版本继续保留。',
        '在原会议拆分每条决议，明确负责人、期限和验收标准，再逐项核对。',
        '在原会议为每项决议登记本轮实际进展。上轮进展不能替代本轮；站内提醒不代表催办送达。',
        '先在原会议逐项人工验收，并选择独立的本轮结果原件；不能用纪要或旧结果代替。',
        '先在原会议核对所有决议并实际归档，再返回确认。本流程不代替参会签收或专业批准。',
    ]
    keys = list(ACTIONS)
    return Definition(code=CODE, name='会议纪要与决议全过程核对',
        purpose='选择原生会议，逐阶段只读核对已有记录和原件。来源变化后重新核对，不重复执行纪要确认、验收或归档。',
        materials=[], steps=[{'key': key, 'title': titles[index], 'instructions': instructions[index],
            'depends_on': [keys[index - 1]] if index else [], 'action': ACTIONS[key],
            'due_days': [1, 3, 4, 7, 10, 12][index]} for index, key in enumerate(keys)])


def linked_templates():
    return [{'domain': 'admin', 'definition': linked_definition().model_dump(mode='json'),
             'status': 'suggested', 'subject_kind': 'meeting'}]


class MeetingWorkflowActions:
    def __init__(self, service):
        self.service, self.lock, self.meetings = service, service.lock, service.meetings

    @staticmethod
    def linked(definition):
        return definition['code'] == CODE or any(step.get('action') in ACTIONS.values()
                                                for step in definition['steps'])

    def validate_definition(self, definition):
        expected = linked_definition().model_dump(mode='json')
        if definition['code'] != CODE or definition['materials']:
            raise ValueError('会议核对流程须选择原会议，不使用手填编号或自由文本材料替代事实。')
        steps = {step['key']: step for step in definition['steps']}
        if set(steps) != set(ACTIONS):
            raise ValueError('会议流程须保留记录、纪要、决议、进展、验收和归档六步核对。')
        for standard in expected['steps']:
            current = steps[standard['key']]
            if any(current.get(part) != standard.get(part) for part in
                   ('action', 'when', 'depends_on', 'materials', 'optional', 'action_input')):
                raise ValueError('会议核对阶段和办理顺序不能更改；可以调整说明与核对期限。')

    def row(self, binding, db):
        if binding.get('domain') != 'admin' or binding.get('kind') != 'meeting':
            raise Conflict('请从会议决议台账选择本次原会议。')
        row = self.service.admin.get(binding['id'], db)
        data = self.meetings._require_evidence_schema(row)
        if data['status'] not in {'draft', 'confirmed', 'archived'}:
            raise Conflict('原会议状态暂不能核对，请保留记录并检查原台账。')
        return row

    def binding(self, row):
        self.meetings._require_evidence_schema(row)
        data = row['data']
        return {'domain': 'admin', 'kind': 'meeting', 'id': row['id'], 'version': row['version'],
                'label': data['title'], 'code': data['code']}

    @staticmethod
    def validate_binding(binding):
        if binding.get('domain') != 'admin' or binding.get('kind') != 'meeting':
            raise Conflict('请选择有原件留存的专用会议；旧文本会议不能自动补造证据。')

    def stage(self, action, row, db):
        data = self.meetings._require_evidence_schema(row)
        if action == ACTIONS['record']:
            basis = {key: data[key] for key in ('code', 'title', 'held_on', 'chair', 'agenda')}
            if any(not isinstance(value, str) or not value.strip() for value in basis.values()):
                raise Conflict('会议记录不完整，请返回原会议核对日期、主持人和议题。')
            date.fromisoformat(basis['held_on'])
            return {'meeting_id': row['id'], 'record': basis}
        if not data.get('minutes') or data['status'] == 'draft':
            raise Conflict('请先在原会议上传并确认本次纪要，再返回核对。')
        self.meetings._check_minutes(row['id'], data, db)
        minutes = data['minutes']
        minute_basis = {'meeting_id': row['id'], 'minutes': deepcopy(minutes),
                        'minutes_fingerprint': self.meetings._fingerprint(minutes)}
        if action == ACTIONS['minutes']:
            return minute_basis
        if not data['decisions']:
            raise Conflict('请先在原会议拆分决议，明确每项负责人、期限和验收标准。')
        self.meetings._check_evidence(row, db)
        decisions = [{key: item[key] for key in ('id', 'title', 'owner', 'due', 'acceptance_criteria')}
                     for item in data['decisions']]
        basis = {**minute_basis, 'decisions': decisions}
        if action == ACTIONS['decisions']:
            return basis
        progress = []
        for item in data['decisions']:
            current = [entry for entry in item['progress']
                       if entry.get('evidence_round') == item['evidence_round']
                       and entry.get('minutes_revision') == minutes['revision']
                       and entry.get('minutes_fingerprint') == minute_basis['minutes_fingerprint']]
            if not current:
                raise Conflict('请在原会议为每项决议登记本轮实际进展，再返回核对。')
            progress.append({'id': item['id'], 'evidence_round': item['evidence_round'],
                             'minutes_revision': minutes['revision'], 'progress': deepcopy(current)})
        basis = {**basis, 'current_progress': progress}
        if action == ACTIONS['progress']:
            return basis
        if any(item['status'] != 'accepted' or not item.get('accepted') for item in data['decisions']):
            raise Conflict('请先在原会议逐项核对并验收本轮结果，保存独立实际结果凭据。')
        basis['acceptance'] = [{'id': item['id'], 'evidence_round': item['evidence_round'],
                                'accepted': deepcopy(item['accepted'])} for item in data['decisions']]
        if action == ACTIONS['acceptance']:
            return basis
        if action != ACTIONS['archive']:
            raise Conflict('这项会议核对动作不受支持，请核对流程模板。')
        archive = data.get('archive')
        archived = [event for event in data['history'] if event['action'] == 'archived']
        if data['status'] != 'archived' or not archive or not archived or archive != archived[-1]:
            raise Conflict('请先在原会议核对纪要、每项结果和原件并实际归档，再返回确认。')
        return {**basis, 'archive': deepcopy(archive)}

    @staticmethod
    def problem(exc):
        return str(exc) if isinstance(exc, Conflict) else '原会议资料暂不能核对，请保留记录并检查台账与原件。'

    def inspect_case(self, data):
        if not self.linked(data['definition']):
            return None
        binding = data.get('binding')
        with self.lock, self.service.admin.connect() as db:
            try:
                if not binding:
                    raise Conflict('请先选择本次原会议。')
                row = self.row(binding, db)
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
                    snapshot = self.stage(step['action'], row, db)
                    state = {'fingerprint': digest(snapshot), 'snapshot': snapshot, 'problems': []}
                except (Conflict, Missing, ValueError, KeyError, TypeError) as exc:
                    state = {'fingerprint': None, 'snapshot': None, 'problems': [self.problem(exc)]}
                stages[step['key']] = state
                old = data['steps'][step['key']]
                if old['status'] != 'pending':
                    receipt = (old.get('result') or {}).get('business', {})
                    if (receipt.get('id') != row['id'] or receipt.get('action') != step['action']
                            or receipt.get('observational') is not True or state['problems']
                            or receipt.get('fingerprint') != state['fingerprint']
                            or receipt.get('snapshot') != state['snapshot']):
                        stale.add(step['key'])
        while True:
            children = {step['key'] for step in data['definition']['steps'] if stale.intersection(step['depends_on'])}
            if children <= stale:
                break
            stale.update(children)
        subject = {'id': row['id'], 'kind': 'meeting', 'label': row['data']['title'],
                   'code': row['data']['code'], 'status': row['data']['status'],
                   'minutes_revision': (row['data'].get('minutes') or {}).get('revision'),
                   'decisions': len(row['data']['decisions']),
                   'accepted': sum(item['status'] == 'accepted' for item in row['data']['decisions'])}
        return {'subject': subject, 'fingerprint': digest([row['id'], row['version'], stages]),
                'stages': stages, 'stale_steps': sorted(stale), 'problems': [],
                'closed_current': data['status'] == 'completed' and not stale
                    and all(data['steps'][key]['status'] == 'done' and not stages[key]['problems'] for key in ACTIONS)}

    def execute(self, binding, step, actor):
        with self.lock, self.service.admin.connect() as db:
            row = self.row(binding, db)
            snapshot = self.stage(step['action'], row, db)
        return {'domain': 'admin', 'id': row['id'], 'version': row['version'],
                'action': step['action'], 'status': row['data']['status'], 'actor': actor,
                'at': timestamp(), 'observational': True, 'fingerprint': digest(snapshot),
                'snapshot': deepcopy(snapshot)}

    def verify(self, binding):
        with self.lock, self.service.admin.connect() as db:
            row = self.row(binding, db)
            self.stage(ACTIONS['archive'], row, db)
            return row

    def export_snapshot(self, binding):
        with self.lock, self.service.admin.connect() as db:
            row = self.row(binding, db)
            return {'kind': 'meeting', 'snapshot': {'meeting': without_bytes(row),
                    'originals': self.meetings.evidence.metadata(row, db)}, 'exported_at': timestamp()}
