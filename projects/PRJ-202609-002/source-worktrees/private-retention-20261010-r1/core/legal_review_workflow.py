"""B-05 observes native review and owner finalization, never signs a contract."""
from copy import deepcopy
from io import BytesIO
import json
from zipfile import ZipFile

from core.archive_bundle import safe_id, without_bytes
from core.legal_contract_links import source_valid, valid_fields, validate_confirmation
from core.legal_document_archive_verify import risk_review_facts
from core.legal_document_facts import digest
from core.store import Conflict, Missing
from core.workflow_models import Definition
from core.workflows import timestamp

CODE = 'B-05-LINKED'
KIND = 'contract_review'
KEYS = ('intake', 'opinions', 'revisions', 'final')
ACTIONS = tuple('legal.review_' + key for key in KEYS)


def linked_template():
    titles = ('核对合同内容与原件', '核对逐项审阅意见', '核对版本修订结果', '核对本人定稿')
    instructions = (
        '在原合同核对完整正文、附件和合同信息；缺页或内容不完整时先补齐。',
        '在原合同逐项处理审阅线索，未决事项先继续核对，不用流程勾选代替意见。',
        '有前版时逐项核对变更并记录总体意见；本流程不替你接受修订。',
        '先在原合同保存本人定稿，再返回核对；此流程不会替你定稿或签署。',
    )
    definition = Definition(code=CODE, name='合同审查与定稿核对',
        purpose='核对原合同的完整内容、审阅意见、修订和本人定稿。签署与履约另行办理，不作法律判断。',
        steps=[dict(key=key, title=titles[index], instructions=instructions[index],
                    depends_on=[KEYS[index-1]] if index else [], action=ACTIONS[index], due_days=3*(index+1))
               for index, key in enumerate(KEYS)])
    return dict(domain='legal', definition=definition.model_dump(mode='json'), status='suggested', subject_kind=KIND)


def validate_definition(definition):
    expected = linked_template()['definition']
    if (definition.get('code') != CODE or definition.get('materials') != []
            or [step['key'] for step in definition['steps']] != list(KEYS)):
        raise ValueError('合同审查须保留内容、意见、修订和本人定稿四步，请使用完整审查模板。')
    for actual, standard in zip(definition['steps'], expected['steps']):
        if any(actual.get(key) != standard.get(key)
               for key in ('action', 'action_input', 'materials', 'depends_on', 'optional', 'when')):
            raise ValueError('合同审查的必办步骤与顺序不能省略，请重新核对模板。')


class LegalReviewWorkflow:
    def __init__(self, legal):
        self.legal, self.documents = legal, legal.document_versions
        self.milestones, self.lock = legal.milestones, legal.milestones.lock

    def subjects(self, domain):
        if domain != 'legal':
            return []
        with self.lock:
            return [dict(id='review:'+row['id'], kind=KIND, version=row['version'],
                         label=row['data']['fields']['title'], code=row['id'][:8], status=row['data']['status'])
                    for row in self.legal.store.list('contract')
                    if row['data']['status'] in {'active', 'completed', 'archived'}]

    def binding(self, db, domain, selected):
        if domain != 'legal' or not selected.startswith('review:'):
            raise Conflict('请从合同审查清单选择要核对的合同。')
        row, _ = self.source(dict(domain=domain, kind=KIND, id=selected.removeprefix('review:')))
        return dict(domain='legal', kind=KIND, id=row['id'], version=row['version'],
                    label=row['data']['fields']['title'], code=row['id'][:8])

    @staticmethod
    def validate_binding(definition, binding):
        validate_definition(definition)
        if binding.get('domain') != 'legal' or binding.get('kind') != KIND:
            raise Conflict('请为合同审查选择对应合同，不能使用履约或签署对象代替。')

    def source(self, binding):
        if binding.get('domain') != 'legal' or binding.get('kind') != KIND:
            raise Conflict('所选资料不属于合同审查，请重新选择合同。')
        with self.lock, self.legal.store.connect() as db:
            row = self.milestones.contract(safe_id(binding['id']), db)
            data = row['data']
            source_valid(row)
            self.milestones.source(row)
            self.documents.ledger(row)
            if data['status'] not in {'active', 'completed', 'archived'}:
                raise Conflict('请先核对当前合同信息，旧版或未核对的合同不能继续审查。')
            if not valid_fields(data.get('fields')):
                raise Conflict('合同信息不完整，请先对照原件核对。')
            validate_confirmation(self.legal.store, data, db)
            original = data.get('source_document')
            intake = dict(contract_id=row['id'], source_sha256=data['source_sha256'],
                          fields=deepcopy(data['fields']), review=deepcopy(data['review']),
                          source_document={key: original[key] for key in ('filename','size','sha256','text_sha256')}
                                          if original else None)
            stages = {ACTIONS[0]: dict(snapshot=intake, problems=[])}
            try:
                reviewed = risk_review_facts(data['source'], data['source_sha256'], data.get('risk_review'),
                                              present='risk_review' in data, context=row)
                stages[ACTIONS[1]] = dict(snapshot=dict(contract_id=row['id'], facts=deepcopy(reviewed),
                    checklist=deepcopy(data.get('risk_review'))), problems=[])
            except (ValueError, KeyError, TypeError, AttributeError):
                stages[ACTIONS[1]] = dict(snapshot=None, problems=['审阅意见仍有待核对项，请先在原合同逐项处理。'])
            try:
                facts = self.documents.facts(row, db)
                stages[ACTIONS[2]] = dict(snapshot=deepcopy(facts), problems=[])
            except (Conflict, Missing, ValueError, KeyError, TypeError, AttributeError):
                stages[ACTIONS[2]] = dict(snapshot=None, problems=['修订或审阅依据尚未核对完整，请先在原合同处理。'])
            state = self.documents.state(row, db)
            stages[ACTIONS[3]] = (dict(snapshot=deepcopy(state['finalization']['record']), problems=[])
                if state['finalization']['current'] else
                dict(snapshot=None, problems=['还没有有效的本人定稿，请先在原合同完整核对后保存定稿。']))
            check = dict(stages=stages, document=state, problems=[])
            check['fingerprint'] = digest([row['id'], row['version'], check])
            return row, check

    @staticmethod
    def stage(action, row, check):
        if action not in ACTIONS:
            raise Conflict('这一步不属于合同审查，请重新核对流程。')
        result = check['stages'][action]
        if result['problems']:
            raise Conflict(result['problems'][0])
        return deepcopy(result['snapshot'])

    def inspect_case(self, data):
        binding = data.get('binding')
        if not binding:
            return None
        try:
            row, check = self.source(binding)
        except (Conflict, Missing, ValueError, KeyError, TypeError, AttributeError):
            problem = '关联合同暂不能核对，请打开原合同检查当前版本和原件。'
            return dict(subject=None, fingerprint=digest([binding, 'unavailable']), problems=[problem],
                stages={step['key']: dict(fingerprint=None, snapshot=None, problems=[problem])
                        for step in data['definition']['steps']},
                stale_steps=[key for key, item in data['steps'].items() if item['status'] != 'pending'],
                closed_current=False)
        stages, stale = {}, set()
        for step in data['definition']['steps']:
            try:
                snapshot = self.stage(step['action'], row, check)
                value = dict(fingerprint=digest(snapshot), snapshot=snapshot, problems=[])
            except Conflict as error:
                value = dict(fingerprint=None, snapshot=None, problems=[str(error)])
            stages[step['key']] = value
            previous = data['steps'][step['key']]
            if previous['status'] != 'pending':
                receipt = (previous.get('result') or {}).get('business') or {}
                if (value['problems'] or receipt.get('id') != row['id'] or receipt.get('action') != step['action']
                        or receipt.get('observational') is not True or receipt.get('fingerprint') != value['fingerprint']):
                    stale.add(step['key'])
        while True:
            children = {step['key'] for step in data['definition']['steps'] if stale.intersection(step['depends_on'])}
            if children <= stale:
                break
            stale.update(children)
        return dict(subject=dict(id=row['id'], kind=KIND, label=row['data']['fields']['title'],
                    code=row['id'][:8], status=row['data']['status'], finalized=check['document']['finalization']['current']),
            fingerprint=digest([row['id'], row['version'], check['fingerprint'], stages]),
            stages=stages, stale_steps=sorted(stale), problems=[],
            closed_current=data['status'] == 'completed' and not stale
                           and all(item['status'] == 'done' for item in data['steps'].values())
                           and not any(value['problems'] for value in stages.values()))

    def execute(self, db, domain, binding, step, materials, case_id, step_key, actor, note):
        with self.lock:
            if domain != 'legal':
                raise Conflict('请从法务流程核对本次合同。')
            row, check = self.source(binding)
            snapshot = self.stage(step['action'], row, check)
            stored = db.execute('SELECT data FROM records WHERE id=? AND kind=?', (case_id, 'workflow_case')).fetchone()
            if stored is None:
                raise Missing('办理记录不存在，请刷新后重新打开。')
            observed = self.inspect_case(json.loads(stored[0]))
            return dict(domain='legal', id=row['id'], version=row['version'], action=step['action'],
                status=row['data']['status'], actor=actor, at=timestamp(), observational=True,
                fingerprint=digest(snapshot), source_fingerprint=observed['fingerprint'], snapshot=snapshot)

    def verify(self, db, domain, binding):
        row, check = self.source(binding)
        self.stage(ACTIONS[-1], row, check)
        return row

    def export_snapshot(self, binding):
        row, check = self.source(binding)
        return dict(kind=KIND, snapshot=dict(contract=without_bytes(row), review=check), exported_at=timestamp())

    def package(self, identifier):
        from core.legal_document_archive import archive_documents
        # A retained-source container may include unsigned or superseded text.
        # Current review/finalization is proved separately by the outer archive.
        return archive_documents(self.documents, safe_id(identifier), historical=True)

    def collect(self, bundle, binding, relationship='current-binding', seen=None):
        from core.legal_document_workflow_actions import material_snapshot
        if binding.get('domain') != 'legal' or binding.get('kind') != KIND:
            raise Conflict('关联审查资料归属不一致，请保留历史并重新核对合同。')
        identifier = safe_id(binding['id'])
        raw = self.package(identifier)
        with ZipFile(BytesIO(raw)) as packet:
            manifest = json.loads(packet.read('manifest.json'))
        bundle.add('reviews/'+identifier+'/materials.zip', raw, 'contract-review-source-materials',
                   owner_id=identifier, relationship=relationship)
        bundle.sources.append(dict(domain='legal', kind=KIND, id=identifier,
            version=manifest['contract']['version'], relationship=relationship))
        def current_materials():
            with ZipFile(BytesIO(self.package(identifier))) as packet:
                return material_snapshot(json.loads(packet.read('manifest.json')))
        bundle.guard(current_materials, material_snapshot(manifest))
