"""Five observations of native document facts; never sign/finalize from a SOP."""
from copy import deepcopy
from io import BytesIO
import json
from zipfile import ZipFile

from core.archive_bundle import safe_id, without_bytes
from core.legal_document_facts import digest
from core.store import Conflict, Missing
from core.workflows import timestamp

ACTIONS = ('legal.document_review', 'legal.document_final', 'legal.document_sign',
           'legal.document_match', 'legal.document_materials')
KEYS = ('review', 'final', 'sign', 'match', 'materials')


def validate_definition(definition):
    controls = [s for s in definition['steps'] if s.get('action', 'record') != 'record']
    if (sorted(s['action'] for s in controls) != sorted(ACTIONS)
            or any(s.get('optional') or s.get('when') is not None for s in controls)):
        raise ValueError('文稿办理须保留内容、定稿、签署、文件对应和交接资料五个必办核对步骤。')
    graph = {s['key']: s['depends_on'] for s in definition['steps']}
    def ancestors(key):
        result, pending = set(), list(graph[key])
        while pending:
            parent = pending.pop()
            if parent not in graph or parent == key:
                raise ValueError('请核对文稿办理步骤的先后顺序。')
            if parent not in result:
                result.add(parent)
                pending.extend(graph[parent])
        return result
    selected = {s['action']: s['key'] for s in controls}
    for previous, current in zip(ACTIONS, ACTIONS[1:]):
        if selected[previous] not in ancestors(selected[current]):
            raise ValueError('请依次核对内容、本人定稿、签署、已签文件和交接资料。')


def material_snapshot(manifest):
    """Exclude export-time randomness, not file bytes or selected-source identity."""
    return {key: deepcopy(manifest[key]) for key in ('format', 'contract', 'files', 'sources')}


class DocumentWorkflowActions:
    def __init__(self, legal):
        self.legal, self.documents = legal, legal.document_versions
        self.lock = legal.milestones.lock

    def subjects(self, domain):
        if domain != 'legal':
            return []
        return [{'id': 'document:' + row['id'], 'version': row['version'],
                 'kind': 'contract_document', 'label': row['data']['fields']['title'],
                 'code': row['id'][:8], 'status': row['data']['status']}
                for row in self.legal.store.list('contract')
                if row['data']['status'] in {'active', 'completed', 'archived'}]

    def source(self, binding):
        if binding.get('domain') != 'legal' or binding.get('kind') != 'contract_document':
            raise Conflict('请从文稿办理清单选择合同，不可关联其他职能资料。')
        with self.lock, self.legal.store.connect() as db:
            row = self.documents.milestones.contract(safe_id(binding['id']), db)
            state = self.documents.state(row, db)
            problems = list(state['proposal']['problems'])
            if row['data']['status'] not in {'active', 'completed', 'archived'}:
                problems.append('这份合同尚未核对或已被新版本替代，请选择当前合同。')
            check = {'document': state, 'problems': problems}
            check['fingerprint'] = digest(check)
            return row, check

    def binding(self, db, domain, subject_id):
        if domain != 'legal' or not subject_id.startswith('document:'):
            raise Conflict('请为文稿办理选择已核对的合同。')
        row, _ = self.source({'domain': domain, 'kind': 'contract_document',
                              'id': subject_id.removeprefix('document:')})
        if row['data']['status'] not in {'active', 'completed', 'archived'}:
            raise Conflict('请先核对合同；旧版本不能作为当前文稿办理对象。')
        return {'domain': 'legal', 'kind': 'contract_document', 'id': row['id'],
                'version': row['version'], 'label': row['data']['fields']['title'], 'code': row['id'][:8]}

    @staticmethod
    def validate_binding(definition, binding):
        if (binding.get('domain') != 'legal' or binding.get('kind') != 'contract_document'
                or not any(step.get('action') in ACTIONS for step in definition['steps'])):
            raise Conflict('请使用合同文稿办理模板，并选择对应合同。')
        validate_definition(definition)

    def package(self, identifier, *, historical=False):
        from core.legal_document_archive import archive_documents
        return archive_documents(self.documents, identifier, historical=historical)

    def stage(self, action, row, check):
        if action not in ACTIONS:
            raise Conflict('此步骤不属于文稿办理，请检查流程模板。')
        if check['problems']:
            raise Conflict(check['problems'][0])
        state = check['document']
        if action == ACTIONS[0]:
            with self.legal.store.connect() as db:
                return self.documents.facts(row, db)
        final = state['finalization']
        if not final['current']:
            raise Conflict('请在原合同核对完整内容并保存本人定稿，再返回确认。')
        if action == ACTIONS[1]:
            return deepcopy(final['record'])
        if not state['execution']['current']:
            raise Conflict('请在原合同登记实际签署情况及原件，再返回核对。')
        if action == ACTIONS[2]:
            return {'finalization_id': final['record']['id'],
                    'execution': deepcopy(state['execution']['record'])}
        if not state['signed']['current']:
            raise Conflict('请逐页核对已签文件与当前定稿的对应关系，并在原合同保存。')
        if action == ACTIONS[3]:
            return deepcopy(state['signed']['record'])
        raw = self.package(row['id'])
        with ZipFile(BytesIO(raw)) as packet:
            return material_snapshot(json.loads(packet.read('manifest.json')))

    def inspect_case(self, data):
        binding = data.get('binding')
        if not binding:
            return None
        try:
            row, check = self.source(binding)
        except (Missing, Conflict, ValueError, KeyError, TypeError):
            problem = '关联文稿暂不能核对，请打开原合同检查，或更正办理对象。'
            return {'subject': None, 'fingerprint': digest([binding, 'unavailable']),
                    'stages': {s['key']: {'fingerprint': None, 'snapshot': None, 'problems': [problem]}
                               for s in data['definition']['steps'] if s.get('action') in ACTIONS},
                    'stale_steps': [key for key, value in data['steps'].items() if value['status'] != 'pending'],
                    'closed_current': False, 'problems': [problem]}
        stages, stale = {}, set()
        for step in data['definition']['steps']:
            if step.get('action', 'record') == 'record':
                continue
            try:
                snapshot = self.stage(step['action'], row, check)
                state = {'fingerprint': digest(snapshot), 'snapshot': snapshot, 'problems': []}
            except (Conflict, Missing, ValueError, KeyError, TypeError) as error:
                state = {'fingerprint': None, 'snapshot': None,
                         'problems': [str(error) if isinstance(error, (Conflict, Missing))
                                      else '文稿资料暂不能核对，请保留原件并检查记录。']}
            stages[step['key']] = state
            old = data['steps'][step['key']]
            if old['status'] != 'pending':
                receipt = (old.get('result') or {}).get('business', {})
                if (state['problems'] or receipt.get('id') != row['id']
                        or receipt.get('action') != step['action']
                        or receipt.get('fingerprint') != state['fingerprint']):
                    stale.add(step['key'])
        while True:
            children = {s['key'] for s in data['definition']['steps'] if stale.intersection(s['depends_on'])}
            if children <= stale:
                break
            stale.update(children)
        document = check['document']
        return {'subject': {'id': row['id'], 'kind': 'contract_document', 'code': row['id'][:8],
                           'label': row['data']['fields']['title'], 'status': row['data']['status'],
                           'stage': document['stage'], 'finalized': document['finalization']['current'],
                           'signed': document['execution']['current'], 'matched': document['signed']['current']},
                'fingerprint': digest([row['id'], row['version'], check['fingerprint'], stages]),
                'stages': stages, 'stale_steps': sorted(stale), 'problems': check['problems'],
                'closed_current': data['status'] == 'completed' and not stale
                                  and bool(stages) and not stages[next(s['key'] for s in data['definition']['steps']
                                                                     if s.get('action') == ACTIONS[-1])].get('problems')
                                  and document['package_available']}

    def execute(self, db, domain, binding, step, materials, case_id, step_key, actor, note):
        row, check = self.source(binding)
        snapshot = self.stage(step['action'], row, check)
        before = db.execute('SELECT data FROM records WHERE id=? AND kind=?', (case_id, 'workflow_case')).fetchone()
        if before is None:
            raise Missing('办理记录不存在，请刷新后重新打开。')
        source_fingerprint = self.inspect_case(json.loads(before[0]))['fingerprint']
        return {'domain': 'legal', 'id': row['id'], 'version': row['version'], 'action': step['action'],
                'status': row['data']['status'], 'actor': actor, 'at': timestamp(), 'observational': True,
                'fingerprint': digest(snapshot), 'source_fingerprint': source_fingerprint,
                'snapshot': deepcopy(snapshot)}

    def verify(self, db, domain, binding):
        row, check = self.source(binding)
        self.stage(ACTIONS[-1], row, check)
        return row

    def export_snapshot(self, binding):
        row, check = self.source(binding)
        return {'kind': 'contract_document', 'snapshot': {'contract': without_bytes(row), 'document': check['document']},
                'exported_at': timestamp()}

    def collect(self, bundle, binding, relationship='current-binding', seen=None):
        identifier = safe_id(binding['id'])
        raw = self.package(identifier, historical=relationship != 'current-binding')
        with ZipFile(BytesIO(raw)) as packet:
            manifest = json.loads(packet.read('manifest.json'))
        bundle.add('documents/' + identifier + '/materials.zip', raw, 'contract-document-materials',
                   owner_id=identifier, relationship=relationship)
        bundle.sources.append({'domain': 'legal', 'kind': 'contract_document', 'id': identifier,
                               'version': manifest['contract']['version'], 'relationship': relationship})
        def read_materials():
            current = self.package(identifier, historical=relationship != 'current-binding')
            with ZipFile(BytesIO(current)) as packet:
                return material_snapshot(json.loads(packet.read('manifest.json')))
        bundle.guard(read_materials, material_snapshot(manifest))


def linked_template():
    from core.workflow_models import Definition
    titles = ('核对文稿内容与修订', '核对本人定稿', '核对实际签署登记',
              '核对已签文件与定稿', '整理文稿交接资料')
    definition = Definition(code='B-06-DOCUMENTS', name='合同文稿办理',
        purpose='核对文稿、本人定稿和已签文件，整理交接资料；合同履约另外办理。', steps=[
            {'key': key, 'title': titles[index],
             'instructions': '先在原合同保存本步实际结果，再返回对照原件核对；本流程不会替你定稿或签署。',
             'depends_on': [KEYS[index-1]] if index else [], 'action': ACTIONS[index],
             'due_days': 3*(index+1)} for index, key in enumerate(KEYS)])
    return {'domain': 'legal', 'definition': definition.model_dump(mode='json'),
            'status': 'suggested', 'subject_kind': 'contract_document'}
