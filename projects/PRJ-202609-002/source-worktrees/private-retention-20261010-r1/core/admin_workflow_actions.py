"""Observe native seal and document facts without performing either business action."""
from copy import deepcopy
from hashlib import sha256

from core.archive_bundle import without_bytes
from core.store import Conflict, Missing, encoded
from core.workflow_models import Definition
from core.workflows import Workflows, timestamp
from core.meeting_workflow_actions import MeetingWorkflowActions, ACTIONS as MEETING_ACTIONS
from core.meeting_workflow_actions import linked_templates as meeting_templates
from core.renewal_workflow_actions import RenewalWorkflowActions, ACTIONS as RENEWAL_ACTIONS
from core.renewal_workflow_actions import linked_templates as renewal_templates
from core.purchase_workflow_actions import PurchaseWorkflowActions, ACTIONS as PURCHASE_ACTIONS
from core.purchase_workflow_actions import linked_templates as purchase_templates
from people_domain.workflow_actions import PeopleWorkflowActions
from core.asset_repair_workflow import AssetRepairWorkflow, ACTIONS as REPAIR_ACTIONS
from core.asset_repair_workflow import linked_templates as repair_templates
from core.asset_inventory_workflow import AssetInventoryWorkflow, ACTIONS as INVENTORY_ACTIONS
from core.asset_inventory_workflow import linked_templates as inventory_templates


CODE = 'B-14-LINKED'
ACTIONS = {
    'review': 'admin.seal_review',
    'approve': 'admin.seal_approval',
    'perform': 'admin.seal_result',
    'plain_review': 'admin.document_review',
    'archive': 'admin.document_archive',
}


def digest(value):
    return sha256(encoded(value).encode('utf-8')).hexdigest()


def linked_definition():
    return Definition(code=CODE, name='用印与文件归档台账核对',
        purpose='关联真实文件档案；需用印时同时核对专用用印记录。流程只核对已有结果，不代替批准、盖章或归档。',
        materials=[
            {'key': 'handling', 'label': '本文件是否需要用印', 'kind': 'choice',
             'choices': ['需要用印', '无需用印']},
            {'key': 'seal_id', 'label': '关联用印申请', 'kind': 'text', 'required': False},
        ], steps=[
            {'key': 'review', 'title': '核对用印申请与文件原件',
             'instructions': '先在用印台账建立申请，并分别上传待用印文件与授权依据；核对文件版本和原件一致。',
             'materials': ['seal_id'], 'when': {'material': 'handling', 'equals': '需要用印'},
             'action': ACTIONS['review'], 'due_days': 3},
            {'key': 'approve', 'title': '核对本人批准及授权依据',
             'instructions': '在用印台账登记本人批准、授权出处和独立依据后，再返回核对本步。',
             'depends_on': ['review'], 'when': {'material': 'handling', 'equals': '需要用印'},
             'action': ACTIONS['approve'], 'due_days': 6},
            {'key': 'perform', 'title': '核对线下用印结果',
             'instructions': '线下实际用印后，在用印台账上传独立结果原件并登记日期、份数。',
             'depends_on': ['approve'], 'when': {'material': 'handling', 'equals': '需要用印'},
             'action': ACTIONS['perform'], 'due_days': 9},
            {'key': 'plain_review', 'title': '核对普通文件原件',
             'instructions': '在文件档案上传原件，核对文件系列、分类和版本；无需用印时只走本路径。',
             'when': {'material': 'handling', 'equals': '无需用印'},
             'action': ACTIONS['plain_review'], 'due_days': 9},
            {'key': 'archive', 'title': '核对实际编号归档',
             'instructions': '在文件档案完成编号归档；需用印时还须在用印台账完成独立编号归档。借阅未归还时不能确认结案。',
             'depends_on': ['perform', 'plain_review'], 'action': ACTIONS['archive'], 'due_days': 12},
        ])


def linked_templates():
    return [{'domain': 'admin', 'definition': linked_definition().model_dump(mode='json'),
             'status': 'suggested', 'subject_kind': 'document_archive'}] + meeting_templates() + renewal_templates() + purchase_templates() + repair_templates() + inventory_templates()


class AdminWorkflowActions(PeopleWorkflowActions):
    def __init__(self, service):
        super().__init__(service)
        self.documents, self.seals = service.documents, service.seals
        self.meeting_workflows = MeetingWorkflowActions(service)
        self.renewal_workflows = RenewalWorkflowActions(service)
        self.purchase_workflows = PurchaseWorkflowActions(service)
        self.asset_repairs = AssetRepairWorkflow(self)
        self.asset_inventories = AssetInventoryWorkflow(service)

    @staticmethod
    def _linked(definition):
        return definition['code'] == CODE or any(step.get('action') in ACTIONS.values()
                                                 for step in definition['steps'])

    def validate_definition(self, definition):
        if self.asset_inventories.linked(definition):
            return self.asset_inventories.validate_definition(definition)
        if self.asset_repairs.linked(definition):
            return self.asset_repairs.validate_definition(definition)
        if self.purchase_workflows.linked(definition):
            return self.purchase_workflows.validate_definition(definition)
        if self.renewal_workflows.linked(definition):
            return self.renewal_workflows.validate_definition(definition)
        if self.meeting_workflows.linked(definition):
            return self.meeting_workflows.validate_definition(definition)
        if not self._linked(definition):
            return
        expected = linked_definition().model_dump(mode='json')
        fields = {item['key']: item for item in definition['materials']}
        if definition['code'] != CODE or set(fields) != {'handling', 'seal_id'}:
            raise ValueError('关联文件流程须保留办理情况和用印记录选择。')
        for key in fields:
            standard = next(item for item in expected['materials'] if item['key'] == key)
            if any(fields[key].get(part) != standard.get(part) for part in ('kind', 'required', 'choices')):
                raise ValueError('关联文件流程的办理情况与材料类型不能更改。')
        steps = {item['key']: item for item in definition['steps']}
        if set(steps) != set(ACTIONS):
            raise ValueError('关联文件流程须保留两条路径及最终归档核对。')
        for standard in expected['steps']:
            current = steps[standard['key']]
            if any(current.get(part) != standard.get(part) for part in
                   ('action', 'when', 'depends_on', 'materials', 'optional', 'action_input')):
                raise ValueError('关联文件流程的步骤路径不能更改；可以调整说明和期限。')

    def subjects(self, domain):
        if domain != 'admin':
            return super().subjects(domain)
        with self.lock:
            rows = [{'id': row['id'], 'version': row['version'], 'kind': row['kind'],
                     'label': row['data'].get('name') or row['data'].get('title'),
                     'code': row['data'].get('code') or row['data'].get('series') or row['id'],
                     'status': row['data']['status'],
                     'evidence_backed': (row['kind'] == 'meeting' and row['data'].get('meeting_evidence_schema') == 1)
                         or (row['kind'] == 'purchase' and bool(row['data'].get('procurement'))),
                     **({'status_label': {'draft': '纪要待确认', 'confirmed': '决议跟进中',
                         'archived': '会议已归档'}.get(row['data']['status'], '待核对')}
                        if row['kind'] == 'meeting' and row['data'].get('meeting_evidence_schema') == 1 else {})}
                    for row in self.service.admin_records() if row['kind'] not in {'document_archive', 'renewal'}]
            rows.extend(dict(id=row['id'], version=row['version'], kind='asset_inventory',
                label=row['data']['title'], code=row['id'], status=row['data']['status'], evidence_backed=True,
                status_label={'open':'盘点中','closed':'已结束','cancelled':'已取消'}.get(row['data']['status'],'待核对'))
                for row in self.service.admin.list('asset_inventory'))
            rows.extend(self.renewal_workflows.subjects())
            rows.extend({'id': row['id'], 'version': row['version'], 'kind': 'document_archive',
                         'label': row['data']['title'],
                         'code': row['data']['series'] + ' · ' + row['data']['version_label'],
                         'status': row['data']['status'],
                         'status_label': '待归档' if row['data']['status'] == 'draft' else '已归档'}
                        for row in self.service.admin.list('document_archive')
                        if row['data'].get('document_schema') == 1 and row['data']['status'] != 'superseded')
        return rows

    def binding(self, db, domain, subject_id):
        if domain != 'admin':
            return super().binding(db, domain, subject_id)
        if subject_id.startswith('renew:'):
            record_id, cycle_id = self.renewal_workflows.parse_selection(subject_id)
            return self.renewal_workflows.binding(self.participant(db, 'admin').get(record_id), cycle_id)
        row = self.participant(db, 'admin').get(subject_id)
        if row['kind'] == 'asset_inventory':
            return self.asset_inventories.binding(row)
        if row['kind'] == 'purchase' and row['data'].get('procurement'):
            return self.purchase_workflows.binding(row)
        if row['kind'] == 'meeting' and row['data'].get('meeting_evidence_schema') == 1:
            return self.meeting_workflows.binding(row)
        if row['kind'] == 'asset':
            binding = super().binding(db, domain, subject_id)
            binding['_native_kind'] = 'asset'
            return binding
        if row['kind'] != 'document_archive':
            return super().binding(db, domain, subject_id)
        if row['data'].get('document_schema') != 1 or row['data']['status'] == 'superseded':
            raise Conflict('请选择当前文件版本；旧版或通用事项不能作为归档依据。')
        data = row['data']
        return {'domain': 'admin', 'kind': 'document_archive', 'id': row['id'],
                'version': row['version'], 'label': data['title'],
                'code': data['series'] + ' · ' + data['version_label']}

    def validate_binding(self, definition, binding):
        native_kind = binding.pop('_native_kind', binding.get('kind'))
        if self.asset_inventories.linked(definition):
            return self.asset_inventories.validate_binding(binding)
        if binding.get('kind') == 'asset_inventory':
            raise Conflict('请选择资产盘点全过程核对模板；普通流程不能代替盘点办理。')
        if self.asset_repairs.linked(definition):
            if native_kind not in {'asset', 'asset_repair'}:
                raise Conflict('请选择本次要维修的资产，不能关联其他行政事项。')
            binding['kind'] = 'asset_repair'
            return self.asset_repairs.validate_binding(binding)
        if binding.get('kind') == 'asset_repair':
            raise Conflict('资产维修事项须使用完整维修流程，不能移入通用核对。')
        if self.purchase_workflows.linked(definition):
            return self.purchase_workflows.validate_binding(binding)
        if binding.get('kind') == 'purchase':
            # Old generic instances remain generic; never relabel them as a
            # fact-checked native B-10 case or silently migrate their history.
            binding.pop('kind')
        if self.renewal_workflows.linked(definition):
            self.renewal_workflows.validate_binding(binding)
        elif binding.get('kind') == 'renewal':
            raise Conflict('请使用续期具体周期核对流程关联此周期，普通行政流程不能替代原生办理。')
        elif self.meeting_workflows.linked(definition):
            self.meeting_workflows.validate_binding(binding)
        elif binding.get('kind') == 'meeting':
            raise Conflict('请使用会议全过程核对流程关联此会议；普通行政流程不能代替会议办理。')
        elif self._linked(definition):
            if binding['domain'] != 'admin' or binding.get('kind') != 'document_archive':
                raise Conflict('请从专用文件档案选择本次办理的文件版本。')
        elif binding.get('kind') == 'document_archive':
            raise Conflict('请使用文件归档台账核对流程关联此文件。')

    def _document(self, binding, db):
        if binding.get('domain') != 'admin' or binding.get('kind') != 'document_archive':
            raise Conflict('关联文件与流程类型不一致，请重新选择。')
        row = self.documents.row(binding['id'], db)
        if row['data'].get('document_schema') != 1 or row['data']['status'] == 'superseded':
            raise Conflict('关联文件已不是当前版本，请选择新版本重新办理。')
        return row

    @staticmethod
    def _valid_metadata(rows):
        if any(row.get('error') for row in rows):
            raise Conflict('关联原件缺失或损坏，请检查原台账。')
        return [{key: row[key] for key in ('id', 'sha256', 'size', 'filename')} for row in rows]

    def _document_basis(self, document, db):
        data = document['data']
        originals = self._valid_metadata(self.documents.files.metadata(document, db))
        if not originals:
            raise Conflict('请先在文件档案上传本次文件原件。')
        return {'id': document['id'], 'series': data['series'], 'title': data['title'],
                'category': data['category'], 'version_label': data['version_label'],
                'previous_id': data['previous_id'], 'originals': originals}

    def _seal(self, materials, document, db):
        identifier = materials.get('seal_id')
        if not identifier:
            raise Conflict('请先选择关联用印申请。')
        try:
            row = self.seals.row(identifier, db)
        except (Missing, ValueError):
            raise Conflict('关联用印申请不存在，请重新选择。') from None
        data = row['data']
        if data.get('seal_schema') != 1 or data['status'] in {'rejected', 'cancelled', 'revoked'}:
            raise Conflict('关联用印申请已失效，请选择当前有效申请。')
        if data['document_version'] != document['data']['version_label']:
            raise Conflict('用印申请的文件版本与所选档案不一致，请核对。')
        problems = self.seals.binding_check(data.get('contract_binding'))
        if problems:
            raise Conflict(problems[0])
        return row

    def _seal_original(self, seal, document, db, doc_basis):
        approval = seal['data'].get('approval')
        if not approval:
            raise Conflict('请先在用印台账核对并登记本人批准。')
        seal_original = self.seals.files.read(seal['id'], approval['document_original_id'], db)[0]
        matches = [item for item in doc_basis['originals'] if item['sha256'] == seal_original['sha256']]
        selected = (document['data'].get('archive') or {}).get('original_id')
        if not matches or (selected and not any(item['id'] == selected for item in matches)):
            raise Conflict('用印批准的文件原件与所选档案版本不一致，请核对。')
        return {key: seal_original[key] for key in ('id', 'sha256', 'size', 'filename')}

    def _stage(self, action, document, seal, db, doc_basis):
        data = document['data']
        if action == ACTIONS['plain_review']:
            return {'document': doc_basis}
        if action == ACTIONS['archive']:
            check = self.documents.check(document, db)
            if not check['current'] or check['borrowed']:
                raise Conflict(check['problems'][0] if check['problems'] else '文件仍在借阅，请先登记归还。')
            archive = data['archive']
            self.documents.files.read(document['id'], archive['original_id'], db)
            result = {'document': doc_basis, 'archive': archive,
                      'retention_until': data['retention_until'], 'borrowed': False,
                      'document_record_version': document['version']}
            if seal:
                if seal['data']['status'] != 'archived' or seal['data'].get('borrow'):
                    raise Conflict('请先在用印台账完成独立编号归档并核对借还。')
                self.seals.require_current(seal, db)
                self._seal_original(seal, document, db, doc_basis)
                result['seal_archive'] = seal['data']['archive']
                result['seal_record_version'] = seal['version']
            return result
        if action not in ACTIONS.values() or not seal:
            raise Conflict('请先选择并核对关联用印申请。')
        sd = seal['data']
        if action == ACTIONS['review']:
            originals = self._valid_metadata(self.seals.files.metadata(seal, db))
            doc_hashes = {doc['sha256'] for doc in doc_basis['originals']}
            matching = [item for item in originals if item['sha256'] in doc_hashes]
            basis = [item for item in originals if item['sha256'] not in doc_hashes]
            if not matching or not basis:
                raise Conflict('请先上传与文件档案一致的待用印原件，以及独立授权依据。')
            return {'document': doc_basis, 'application': {key: sd[key] for key in
                    ('code', 'seal_name', 'purpose', 'copies', 'document_version',
                     'exceptional', 'exception_reason', 'contract_binding')},
                    'matching_original': matching[0], 'authorization_basis': basis[0]}
        original = self._seal_original(seal, document, db, doc_basis)
        approval = sd['approval']
        basis = self._valid_metadata([self.seals.files.read(seal['id'], ref, db)[0]
                                      for ref in approval['authorization_evidence']])
        if not basis or original['id'] in {item['id'] for item in basis}:
            raise Conflict('用印批准缺少独立授权依据，请检查用印台账。')
        approved = {'document': doc_basis, 'approval': approval, 'original': original,
                    'authorization': basis}
        if action == ACTIONS['approve']:
            return approved
        check = self.seals.require_current(seal, db)
        result = sd['result']
        evidence = self._valid_metadata([self.seals.files.read(seal['id'], ref, db)[0]
                                         for ref in result['result_evidence']])
        return {**approved, 'result': result, 'result_evidence': evidence,
                'seal_fingerprint': check['fingerprint']}

    def _source(self, binding, materials, db):
        document = self._document(binding, db)
        if materials.get('handling') == '无需用印' and materials.get('seal_id'):
            raise Conflict('选择无需用印时，请清空关联用印申请并重新核对。')
        seal = self._seal(materials, document, db) if materials.get('handling') == '需要用印' else None
        basis = self._document_basis(document, db)
        return document, seal, basis

    def inspect_case(self, data):
        definition = data['definition']
        if self.asset_inventories.linked(definition):
            return self.asset_inventories.inspect_case(data)
        if self.purchase_workflows.linked(definition):
            return self.purchase_workflows.inspect_case(data)
        if self.renewal_workflows.linked(definition):
            return self.renewal_workflows.inspect_case(data)
        if self.meeting_workflows.linked(definition):
            return self.meeting_workflows.inspect_case(data)
        if not self._linked(definition):
            return None
        binding = data.get('binding')
        with self.lock, self.service.admin.connect() as db:
            try:
                if not binding:
                    raise Conflict('请选择关联文件档案。')
                document, seal, basis = self._source(binding, data['materials'], db)
            except (Conflict, Missing, ValueError, KeyError, TypeError) as exc:
                problem = str(exc) if isinstance(exc, Conflict) else '关联文件资料暂不可核对，请检查原台账。'
                return {'subject': None, 'fingerprint': digest([binding, data['materials'], problem]),
                        'stages': {step['key']: {'fingerprint': None, 'snapshot': None, 'problems': [problem]}
                                   for step in definition['steps']},
                        'stale_steps': [key for key, step in data['steps'].items() if step['status'] != 'pending'],
                        'closed_current': False, 'problems': [problem]}
            stages, stale = {}, set()
            for step in definition['steps']:
                try:
                    snapshot = self._stage(step['action'], document, seal, db, basis)
                    state = {'fingerprint': digest(snapshot), 'snapshot': snapshot, 'problems': []}
                except (Conflict, Missing, ValueError, KeyError, TypeError) as exc:
                    state = {'fingerprint': None, 'snapshot': None, 'problems': [str(exc) if isinstance(exc, Conflict)
                             else '关联业务原件暂不可核对，请检查原台账。']}
                stages[step['key']] = state
                old = data['steps'][step['key']]
                if old['status'] != 'pending':
                    receipt = (old.get('result') or {}).get('business', {})
                    if (receipt.get('fingerprint') != state['fingerprint'] or
                            receipt.get('id') != document['id'] or state['problems']):
                        stale.add(step['key'])
        while True:
            children = {step['key'] for step in definition['steps'] if stale.intersection(step['depends_on'])}
            if children <= stale:
                break
            stale.update(children)
        subject = {'id': document['id'], 'kind': 'document_archive', 'label': document['data']['title'],
                   'code': binding['code'], 'status': document['data']['status'],
                   'seal': {'id': seal['id'], 'code': seal['data']['code'], 'status': seal['data']['status']}
                   if seal else None}
        applicable = {step['key'] for step in definition['steps']
                      if Workflows.applicability(data, step) == 'active'}
        closed = (data['status'] == 'completed' and not stale and
                  all(not stages[key]['problems'] for key in applicable))
        return {'subject': subject, 'fingerprint': digest([document['id'], document['version'],
                    seal['id'] if seal else None, seal['version'] if seal else None, stages]),
                'stages': stages, 'stale_steps': sorted(stale), 'problems': [], 'closed_current': closed}

    def execute(self, db, domain, binding, step, materials, case_id, step_key, actor, note):
        if step['action'] in INVENTORY_ACTIONS.values():
            if domain != 'admin':
                raise Conflict('请返回行政盘点流程核对，不能跨职能办理。')
            return self.asset_inventories.execute(binding, step, actor)
        if step['action'] in REPAIR_ACTIONS.values():
            if domain != 'admin':
                raise Conflict('资产维修不能跨职能办理。')
            return self.asset_repairs.execute(db, binding, step, materials, case_id, step_key, actor, note)
        if step['action'] in PURCHASE_ACTIONS.values():
            if domain != 'admin':
                raise Conflict('请返回行政采购全过程核对流程，不能跨职能办理。')
            return self.purchase_workflows.execute(binding, step, actor)
        if step['action'] in RENEWAL_ACTIONS.values():
            if domain != 'admin':
                raise Conflict('不能跨职能核对续期，请返回行政周期核对流程。')
            return self.renewal_workflows.execute(binding, step, actor)
        if step['action'] in MEETING_ACTIONS.values():
            if domain != 'admin':
                raise Conflict('不能跨职能核对会议，请返回行政会议流程。')
            return self.meeting_workflows.execute(binding, step, actor)
        if step['action'] not in ACTIONS.values():
            from core.asset_confirmation import ASSET_ACTIONS
            from core.asset_confirmed_actions import retain_asset_confirmation
            before, worker = None, None
            if domain == 'admin' and step['action'] in ASSET_ACTIONS:
                row = self.verify(db, domain, binding)
                if row['kind'] == 'asset':
                    before = deepcopy(row)
                    if step['action'] == 'admin.loan':
                        person = self.participant(db, 'people').get(materials.get(step.get('action_input'), ''))
                        worker = {key: person[key] for key in ('id', 'version')} | {
                            key: person['data'][key] for key in ('code', 'name', 'status')}
            receipt = super().execute(db, domain, binding, step, materials, case_id, step_key, actor, note)
            if before is None:
                return receipt
            return retain_asset_confirmation(self, db, binding, before, worker, receipt, step,
                materials, case_id, step_key, actor, note)
        with self.lock, self.service.admin.connect() as admin_db:
            document, seal, basis = self._source(binding, materials, admin_db)
            snapshot = self._stage(step['action'], document, seal, admin_db, basis)
        return {'domain': 'admin', 'id': document['id'], 'version': document['version'],
                'action': step['action'], 'status': document['data']['status'], 'actor': actor,
                'at': timestamp(), 'observational': True, 'fingerprint': digest(snapshot),
                'snapshot': deepcopy(snapshot)}

    def verify(self, db, domain, binding):
        if binding.get('kind') == 'asset_inventory':
            if domain != 'admin':
                raise Conflict('请返回行政盘点流程核对。')
            return self.asset_inventories.verify(binding)
        if binding.get('kind') == 'asset_repair':
            if domain != 'admin':
                raise Conflict('资产维修不能跨职能核对。')
            return self.asset_repairs.verify(db, binding)
        if binding.get('kind') == 'purchase':
            return self.purchase_workflows.verify(binding)
        if binding.get('kind') == 'renewal':
            return self.renewal_workflows.verify(binding)
        if binding.get('kind') == 'meeting':
            return self.meeting_workflows.verify(binding)
        if binding.get('kind') != 'document_archive':
            return super().verify(db, domain, binding)
        with self.lock, self.service.admin.connect() as admin_db:
            row = self._document(binding, admin_db)
            check = self.documents.check(row, admin_db)
            if not check['current'] or check['borrowed']:
                raise Conflict(check['problems'][0] if check['problems'] else '文件借阅尚未归还，请先核对。')
            return row

    def export_snapshot(self, binding):
        if binding.get('kind') == 'asset_inventory':
            return self.asset_inventories.export_snapshot(binding)
        if binding.get('kind') == 'purchase':
            return self.purchase_workflows.export_snapshot(binding)
        if binding.get('kind') == 'renewal':
            return self.renewal_workflows.export_snapshot(binding)
        if binding.get('kind') == 'meeting':
            return self.meeting_workflows.export_snapshot(binding)
        if binding.get('kind') != 'document_archive':
            return None
        with self.lock, self.service.admin.connect() as db:
            row = self._document(binding, db)
            return {'kind': 'document_archive', 'snapshot': {'document': without_bytes(row),
                    'originals': self.documents.files.metadata(row, db),
                    'check': self.documents.check(row, db)}, 'exported_at': timestamp()}
