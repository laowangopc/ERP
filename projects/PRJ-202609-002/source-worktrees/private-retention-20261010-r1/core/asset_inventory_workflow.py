"""B-11 physical-count SOP observes domain-owned facts; no physical or approval actions."""
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

from core.archive_bundle import ArchiveBundle, safe_id, suffix
from core.asset_inventory_archive import inventory_packet
from core.asset_inventory_workflow_verify import inventory_basis, WORKFLOW_CODE, WORKFLOW_STEPS
from core.store import Conflict, Missing, encoded
from core.workflow_files import unpack_attachment
from core.workflow_models import Definition
from core.workflows import timestamp

CODE=WORKFLOW_CODE
ACTIONS={key:'admin.asset_inventory_'+key for key in WORKFLOW_STEPS}


def digest(value):return sha256(encoded(value).encode('utf-8')).hexdigest()


def linked_definition():
    titles=['核对盘点范围','核对逐件实物记录','核对各次差异处理','核对盘点结束结果']
    instructions=[
        '在资产台账新建本次盘点，确认所选资产、盘点日期和开始时的位置及保管人。这里不会替你新建或执行实物盘点。',
        '在原盘点逐件登记实际观察和原件，每件都要核对。重盘后的记录变化须返回重新核对，不能用一句已完成替代。',
        '各次不一致须在原资产登记本人批准出处、核准结果及原件。尚未处理或旧决定未保留时不能确认；没有差异也需核对实物记录。',
        '先在原盘点核对全部资产和差异并结束批次，再返回确认并结案。结果保留为本次历史，不证明资产当前的位置或状况。',
    ]
    return Definition(code=CODE,name='资产盘点全过程核对',
        purpose='关联一个盘点批次，依次核对范围、实物记录、差异决定和结束结果；只记录本人核对，不修改原资产、不代替批准或实物盘点。',
        materials=[],steps=[dict(key=key,title=titles[index],instructions=instructions[index],
            depends_on=[WORKFLOW_STEPS[index-1]] if index else [],action=ACTIONS[key],
            due_days=[1,3,5,7][index]) for index,key in enumerate(WORKFLOW_STEPS)])


def linked_templates():
    return [dict(domain='admin',definition=linked_definition().model_dump(mode='json'),
        status='suggested',subject_kind='asset_inventory')]


class AssetInventoryWorkflow:
    def __init__(self,service):self.service,self.lock,self.assets=service,service.lock,service.assets

    @staticmethod
    def linked(definition):
        return definition['code']==CODE or any(step.get('action') in ACTIONS.values() for step in definition['steps'])

    def validate_definition(self,definition):
        standard=linked_definition().model_dump(mode='json')
        if definition['code']!=CODE or definition['materials']:
            raise ValueError('盘点流程须选择实际盘点批次，不用手填编号或材料代替盘点台账。')
        steps={row['key']:row for row in definition['steps']}
        if set(steps)!=set(WORKFLOW_STEPS):raise ValueError('请保留范围、实物记录、差异处理和结束核对四步。')
        for row in standard['steps']:
            if any(steps[row['key']].get(key)!=row.get(key) for key in
                ('action','depends_on','materials','optional','when','action_input')):
                raise ValueError('盘点核对顺序、必做步骤和办理动作不能更改；可修改说明和核对期限。')

    @staticmethod
    def validate_binding(binding):
        if binding.get('domain')!='admin' or binding.get('kind')!='asset_inventory':
            raise Conflict('请选择本次盘点批次，不能用单件资产、采购或其他事项替代。')

    def row(self,binding,db):
        self.validate_binding(binding)
        row=self.assets.inventory(binding['id'],db)
        if row['data']['status'] not in {'open','closed'}:
            raise Conflict('本批盘点已取消，请保留记录并选择实际办理中的盘点。')
        return row

    def binding(self,row):
        if row['kind']!='asset_inventory' or row['data']['status'] not in {'open','closed'}:
            raise Conflict('请选择正在办理或已经结束的盘点批次。')
        return dict(domain='admin',kind='asset_inventory',id=row['id'],version=row['version'],
            label=row['data']['title'],code=row['id'])

    def _catalog(self,row,db):
        references=set();live={}
        for owner,item in row['data']['items'].items():
            counts=item['counts']
            for entry in counts:
                references.update((owner,ref) for ref in entry['evidence_ids'])
                if entry.get('resolution'):
                    references.update((owner,ref) for ref in entry['resolution']['evidence_ids'])
            if item.get('resolution'):
                references.update((owner,ref) for ref in item['resolution']['evidence_ids'])
            if row['data']['status']=='open' and counts and counts[-1]['mismatch']:
                asset=self.assets.asset(owner,db);issue=asset['data'].get('inventory_issue')
                if isinstance(issue,dict) and issue.get('status')=='resolved' and issue.get('inventory_id')==row['id']:
                    from people_domain.assets import facts
                    if issue.get('resolved_facts')!=facts(asset['data']):
                        raise Conflict('差异处理后的资产事实已变化，请回原资产重新核对。')
                    live[owner]=deepcopy(issue)
                    references.update((owner,ref) for ref in issue['evidence_ids'])
        originals=[]
        for owner,ref in sorted(references):
            meta,_=self.assets.files.read(owner,ref,db)
            originals.append({**meta,'path':'originals/'+owner+'/'+ref+'.bin'})
        return originals,live

    def stage(self,action,row,db):
        if action not in ACTIONS.values():raise Conflict('请核对盘点流程模板中的办理步骤。')
        key=next(key for key,name in ACTIONS.items() if name==action)
        originals,live=self._catalog(row,db) if key!='scope' else ([],{})
        try:return inventory_basis(key,row,originals,live_decisions=live,checked_on=self.service.today().isoformat())
        except (KeyError,TypeError,ValueError) as exc:
            messages={'scope':'盘点范围资料不完整，请回原盘点核对资产与日期。',
                'counts':'请先在原盘点逐件核对实物并补齐对应原件。',
                'differences':'盘点差异尚未完整核对，请回原资产核对各次处理决定与原件。',
                'closure':'请先在原盘点结束批次，并核对各次差异历史与原件。'}
            raise Conflict(messages[key]) from None

    @staticmethod
    def problem(exc):
        return str(exc) if isinstance(exc,Conflict) else '盘点资料暂不能核对，请保留记录并检查盘点台账与原件。'

    def inspect_case(self,data):
        if not self.linked(data['definition']):return None
        binding=data.get('binding')
        with self.lock,self.service.admin.connect() as db:
            try:
                if not binding:raise Conflict('请先选择本次盘点批次。')
                row=self.row(binding,db)
            except (Conflict,Missing,ValueError,KeyError,TypeError) as exc:
                problem=self.problem(exc)
                return dict(subject=None,fingerprint=digest([binding,problem]),
                    stages={step['key']:dict(fingerprint=None,snapshot=None,problems=[problem]) for step in data['definition']['steps']},
                    stale_steps=[key for key,step in data['steps'].items() if step['status']!='pending'],
                    current=False,closed_current=False,problems=[problem])
            stages,stale={},set()
            for step in data['definition']['steps']:
                try:
                    snapshot=self.stage(step['action'],row,db)
                    state=dict(fingerprint=digest(snapshot),snapshot=snapshot,problems=[])
                except (Conflict,Missing,ValueError,KeyError,TypeError) as exc:
                    state=dict(fingerprint=None,snapshot=None,problems=[self.problem(exc)])
                stages[step['key']]=state;old=data['steps'][step['key']]
                if old['status']!='pending':
                    proof=(old.get('result') or {}).get('business',{})
                    if (proof.get('id')!=row['id'] or proof.get('action')!=step['action'] or proof.get('observational') is not True
                        or state['problems'] or proof.get('fingerprint')!=state['fingerprint'] or proof.get('snapshot')!=state['snapshot']):
                        stale.add(step['key'])
        while True:
            children={step['key'] for step in data['definition']['steps'] if stale.intersection(step['depends_on'])}
            if children<=stale:break
            stale.update(children)
        return dict(subject=dict(id=row['id'],kind='asset_inventory',label=row['data']['title'],code=row['id'],
            status=row['data']['status'],assets=len(row['data']['items'])),
            fingerprint=digest([row['id'],row['version'],stages]),stages=stages,stale_steps=sorted(stale),problems=[],
            current=not stale and all(not value['problems'] for value in stages.values()),
            closed_current=data['status']=='completed' and not stale and all(data['steps'][key]['status']=='done'
                and not stages[key]['problems'] for key in WORKFLOW_STEPS))

    def execute(self,binding,step,actor):
        with self.lock,self.service.admin.connect() as db:
            row=self.row(binding,db);snapshot=self.stage(step['action'],row,db)
        return dict(domain='admin',id=row['id'],version=row['version'],action=step['action'],status=row['data']['status'],
            actor=actor,at=timestamp(),observational=True,fingerprint=digest(snapshot),snapshot=deepcopy(snapshot))

    def verify(self,binding):
        with self.lock,self.service.admin.connect() as db:
            row=self.row(binding,db);self.stage(ACTIONS['closure'],row,db);return row

    def export_snapshot(self,binding):
        with self.lock,self.service.admin.connect() as db:
            row=self.row(binding,db);originals,_=self._catalog(row,db)
            return dict(kind='asset_inventory',snapshot=dict(inventory=deepcopy(row),originals=originals),exported_at=timestamp())


README='''# 盘点流程与本批历史材料

保留这条流程的核对记录、直接上传资料以及本次所选已结束盘点的原件包。inventory/native.zip 保存批次开始、逐次实物记录、各次本人差异决定与结束快照；后续资产变化不替代本批历史。
流程只核对台账和原件，不执行实物盘点、批准、付款、报废或专业结论。完整性校验不证明原件真实、当前保管责任或批准权限；请只交给有权接收的人。旧下载不能撤回，资料改变后应回工作台重新核对。
本包的原生材料仅覆盖当前所选批次；流程中曾经改选的其他批次保留历史引用，不冒充当前批次的完成依据。
使用可信工作台提供的校验器运行 python -I -S -B Verify-Archive.py 包路径。只读、不联网、不解压；不要执行来源不明 ZIP 中自带的脚本。
'''


def archive_inventory_case(workflows,identifier):
    from core.workflow_archive import stable_export
    from core.archive_verify import verify_generic_workflow
    with workflows._lock():
        envelope=workflows.export_case(identifier);row=envelope['payload']['case'];data=row['data']
        if data['definition']['code']!=CODE or data['status']!='completed' or not row.get('business_check',{}).get('closed_current'):
            raise Conflict('盘点流程尚未有效结案，请先完成实物记录、差异处理与批次结束核对。')
        native=inventory_packet(workflows.business.service.assets,data['binding']['id'],workflows.mode)
        with ZipFile(BytesIO(native)) as package:
            native_manifest=__import__('json').loads(package.read('manifest.json'))
            native_record=__import__('json').loads(package.read('inventory/record.json'))
        native_row=native_record['inventory']
        bundle=ArchiveBundle();bundle.json('workflow/record.json',envelope,'workflow-record')
        for attachment in envelope['payload']['attachments']:
            meta,raw=unpack_attachment(attachment,identifier)
            bundle.add('workflow/originals/'+safe_id(attachment['id'])+suffix(meta['filename']),raw,'workflow-original',
                attachment_id=attachment['id'],filename=meta['filename'],mime=meta['mime'],material_key=meta['material_key'])
        bundle.add('inventory/native.zip',native,'asset-inventory-native-archive',inventory_id=native_row['id'],inventory_version=native_row['version'])
        helper=Path(__file__).with_name('asset_inventory_workflow_verify.py').read_bytes()
        validator=Path(__file__).with_name('archive_verify.py').read_bytes()
        bundle.add('Verify-Archive.py',helper+b'\n'+validator,'verification-tool')
        bundle.add('README.md',README.encode('utf-8'),'instructions')
        bundle.sources=[dict(domain='admin',kind='workflow_case',id=identifier,version=row['version']),*native_manifest['sources']]
        bundle.guard(lambda:stable_export(workflows.export_case(identifier)),stable_export(envelope))
        binding=data['binding']
        raw=bundle.finish(format='function-workflow-archive/1',domain='admin',mode=workflows.mode,
            workflow=dict(id=identifier,version=row['version'],status='completed'),
            business=dict(id=binding['id'],kind=binding['kind'],version=binding['version'],workflow_binding=binding),
            scope='workflow-record-and-direct-evidence',closed_at_export=True,
            native_inventory=dict(id=native_row['id'],version=native_row['version'],status='closed',path='inventory/native.zip'),
            historical_only=True,current_asset_validated=False,professional_approval_verified=False,source_authenticity_verified=False)
        with ZipFile(BytesIO(raw)) as package:
            manifest=__import__('json').loads(package.read('manifest.json'))
            verify_generic_workflow(package,manifest,envelope['payload'],package.namelist(),envelope)
        return raw
