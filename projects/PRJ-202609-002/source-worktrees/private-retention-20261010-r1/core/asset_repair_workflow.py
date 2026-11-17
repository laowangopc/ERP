"""B-11 repair reuses native asset rules and the existing attached transaction.

No vendor calls, payments or physical repair are performed. Owner confirmation
records the already approved/occurred facts, never a model's suggested outcome.
"""
from copy import deepcopy
from datetime import date
import base64
from uuid import UUID
from core.store import Conflict, Missing, encoded
from core.workflow_models import Definition
from core.record_evidence import RecordEvidence
from core.workflow_files import unpack_attachment, MAX_CASE_BYTES
from people_domain.assets import AssetAction, now

CODE='B-11-REPAIR'
ACTIONS={'start':'admin.asset_repair_start','finish':'admin.asset_repair_finish',
    'reconcile':'admin.asset_repair_review'}

def linked_definition():
    return Definition(code=CODE,name='资产维修与结果核对',
        purpose='对照本资产批准和结果原件，登记实际送修与维修结果，最后核对归档。不会联络维修方、付款或维修实物。',
        materials=[{'key':key,'label':label,'kind':kind,**extra} for key,label,kind,extra in [
            ('vendor','维修服务方','text',{}),('started','实际送修日期','date',{}),
            ('due','预计完成日期','date',{}),('approval','批准依据或记录编号','text',{}),
            ('approval_original','送修批准原件','text',{}),('finished','实际完成日期','date',{}),
            ('cost','已核对维修金额','money',{}),
            ('outcome','实际维修结果','choice',{'choices':['正常可用','仍有损坏']}),
            ('result_original','独立维修结果原件','file',{})]],
        steps=[{'key':'start','title':'核对批准并登记实际送修',
            'instructions':'先在资产办理页上传批准依据；选择本资产原件，核对服务方及实际送修事实后确认。',
            'materials':['vendor','started','due','approval','approval_original'], 'action':ACTIONS['start'],'due_days':3},
            {'key':'finish','title':'核对原件并登记维修结果',
            'instructions':'实际维修完成后在本流程上传独立工单或结果原件，核对实际日期、金额和资产状况。确认时该原件与维修结果同事务留在资产台账。',
            'materials':['finished','cost','outcome','result_original'], 'depends_on':['start'],
            'action':ACTIONS['finish'],'due_days':10},
            {'key':'reconcile','title':'核对维修结果及台账归档',
            'instructions':'逐项核对本轮服务方、维修结果、保管责任、原件及金额。仍有损坏须另行处理，不能认定正常可用。',
            'depends_on':['finish'],'action':ACTIONS['reconcile'],'due_days':12}])

def linked_templates():
    return [{'domain':'admin','definition':linked_definition().model_dump(mode='json'),
        'status':'suggested','subject_kind':'asset'}]

class Reader:
    def __init__(self,participant):self.participant=participant
    def get(self,identifier,db=None):return self.participant.get(identifier)

class AssetRepairWorkflow:
    def __init__(self,business):self.business,self.service=business,business.service
    @staticmethod
    def linked(definition):
        return definition['code']==CODE or any(s.get('action') in ACTIONS.values() for s in definition['steps'])
    def validate_definition(self,definition):
        standard=linked_definition().model_dump(mode='json')
        if definition['code']!=CODE:raise ValueError('资产维修动作须使用完整维修流程，不能作为通用步骤。')
        fields={x['key']:x for x in definition['materials']}
        if set(fields)!={x['key'] for x in standard['materials']}:raise ValueError('请保留维修批准、日期、金额、结果和两件独立原件。')
        for field in standard['materials']:
            if any(fields[field['key']].get(k)!=field.get(k) for k in ('kind','required','choices')):
                raise ValueError('维修材料类型及结果选项不能更改。')
        steps={x['key']:x for x in definition['steps']}
        if set(steps)!=set(ACTIONS):raise ValueError('请保留送修、结果和归档核对三步。')
        for step in standard['steps']:
            if any(steps[step['key']].get(k)!=step.get(k) for k in ('action','depends_on','materials','when','optional','action_input')):
                raise ValueError('维修流程的执行动作、前置关系和本人核对材料不能更改。')
    @staticmethod
    def validate_binding(binding):
        if binding.get('domain')!='admin' or binding.get('kind')!='asset_repair':
            raise Conflict('请选择本次要维修的资产，不能关联报修、采购或其他职能。')
    def verify(self,db,binding):
        self.validate_binding(binding)
        row=self.business.participant(db,'admin').get(binding['id'])
        if row['kind']!='asset' or row['version']!=binding['version']:
            raise Conflict('资产已变化，请重新核对原资产；旧批准不能继续执行。')
        return row
    def files(self,db):
        return RecordEvidence(Reader(self.business.participant(db,'admin')),'asset',self.service.lock)
    def retain_result(self,db,participant,files,row,reference,case_id,actor):
        # A result can arrive after sending for repair, without silently rebinding
        # or weakening the asset version gate. Copy only this verified case file.
        from core.store import Store
        from uuid import uuid4
        attachment=Store.row(db.execute('SELECT * FROM records WHERE id=?',(reference,)).fetchone())
        metadata,raw=unpack_attachment(attachment,case_id)
        if metadata['material_key']!='result_original':raise Conflict('请选择本流程的维修结果原件。')
        approved=row['data']['repair']['workflow_approval_original']
        if metadata['sha256']==approved['sha256']:
            raise Conflict('结果原件与送修批准内容相同，不能充当独立结果。')
        existing=[]
        for ref in row['data'].get('originals',[]):
            meta,_=files.read(row['id'],ref,db)
            existing.append(meta)
            if all(meta[k]==metadata[k] for k in ('sha256','size','filename','mime')):
                return row,ref
        if len(existing)>=160 or sum(x['size'] for x in existing)+len(raw)>MAX_CASE_BYTES:
            raise Conflict('资产原件已达容量上限，本次结果未保存，请保留原流程并核对归档方案。')
        ref=str(uuid4())
        data={k:metadata[k] for k in ('filename','mime','size','sha256')}
        data.update(owner_id=row['id'],content_base64=base64.b64encode(raw).decode('ascii'),
            actor=actor,at=now(),reason='本流程已核对的实际维修结果',workflow_source_id=reference,workflow_case_id=case_id)
        db.execute(f'INSERT INTO {participant.alias}.records VALUES(?,?,?,?,NULL)',(ref,'asset_original',0,encoded(data)))
        participant.change({'id':ref,'version':0},data,'created')
        owner=deepcopy(row['data']);owner.setdefault('originals',[]).append(ref)
        return participant.change(row,owner,'workflow.repair_original'),ref
    def execute(self,db,binding,definition,materials,case_id,step_key,actor,note):
        row=self.verify(db,binding)
        participant=self.business.participant(db,'admin')
        files=self.files(db)
        name=definition['action']
        before=deepcopy(row)
        if name==ACTIONS['start']:
            original=str(UUID(materials['approval_original']))
            body=AssetAction(key='sop-repair-'+case_id+'-'+step_key,version=row['version'],action='repair_start',
                note=note,occurred_on=date.fromisoformat(materials['started']),evidence_ids=[original],confirmed=True,
                due=date.fromisoformat(materials['due']),vendor=materials['vendor'],approval_reference=materials['approval'])
        else:
            repair=row['data'].get('repair')
            # The native repair must be the round actually started by this case.
            if not repair or repair.get('workflow_case_id')!=case_id:
                raise Conflict('本轮维修不是由这条流程登记，不能冒用其他维修结果。')
            if name==ACTIONS['finish']:
                supplied={k:materials[k] for k in ('vendor','started','due','approval','approval_original')}
                if supplied != repair.get('workflow_start_inputs'):
                    raise Conflict('送修批准材料已变化，不能用旧批准登记本轮结果。')
                approved=files.read(row['id'],repair['workflow_approval_original']['id'],db)[0]
                if approved != repair['workflow_approval_original']:
                    raise Conflict('本轮批准原件已变化，请保留记录并重新核对。')
                str(UUID(materials['result_original']))
                row,original=self.retain_result(db,participant,files,row,materials['result_original'],case_id,actor)
                repair=row['data']['repair']
                if original in repair['evidence_ids']:
                    raise Conflict('请为维修结果选择独立原件，不能复用送修批准。')
                result=files.read(row['id'],original,db)[0]
                if approved['sha256']==result['sha256']:
                    raise Conflict('结果原件内容与送修依据相同，请核对独立维修结果。')
                body=AssetAction(key='sop-repair-'+case_id+'-'+step_key,version=row['version'],action='repair_finish',
                    note=note,occurred_on=date.fromisoformat(materials['finished']),evidence_ids=[original],confirmed=True,
                    outcome={'正常可用':'working','仍有损坏':'damaged'}[materials['outcome']],amount=materials['cost'])
            elif name==ACTIONS['reconcile']:
                if repair['status']!='closed' or row['data'].get('inventory_id') or row['data'].get('inventory_issue',{}).get('status')=='open':
                    raise Conflict('维修或盘点差异尚未处理，不能核对归档。')
                original=repair.get('workflow_result_original',{}).get('id')
                if (repair.get('closed_on')!=materials['finished'] or repair.get('cost')!=materials['cost']
                        or repair.get('outcome')!={'正常可用':'working','仍有损坏':'damaged'}[materials['outcome']]
                        or repair.get('vendor')!=materials['vendor'] or repair.get('due')!=materials['due']
                        or repair.get('opened_on')!=materials['started'] or repair.get('approval_reference')!=materials['approval']
                        or repair.get('evidence_ids')!=[original]
                        or repair.get('workflow_result_source')!=materials['result_original']):
                    raise Conflict('本轮维修事实与确认材料不同，请保留原记录并核对后续处理。')
                # Both direct originals remain required even after native repair closed.
                proof=files.check(row['id'],[materials['approval_original'],original],db)
                if (files.read(row['id'],proof[0],db)[0] != repair.get('workflow_approval_original')
                        or files.read(row['id'],proof[1],db)[0] != repair.get('workflow_result_original')):
                    raise Conflict('本轮已确认原件变化，不能以当前原件补造旧依据。')
                if files.read(row['id'],proof[0],db)[0]['sha256']==files.read(row['id'],proof[1],db)[0]['sha256']:
                    raise Conflict('两件维修依据并非独立内容，请核对原件。')
                return {'domain':'admin','id':row['id'],'version':row['version'],'action':name,
                    'status':row['data']['status'],'actor':actor,'at':now(),
                    'observational':True,'repair_id':repair['id'],'snapshot':deepcopy(repair)}
            else:raise Conflict('此流程不支持该资产动作。')
        data=self.service.assets.action_data(row,db,body,actor,files=files)
        data['repair']['workflow_case_id']=case_id
        if name==ACTIONS['start']:
            data['repair']['workflow_start_inputs']={k:materials[k] for k in ('vendor','started','due','approval','approval_original')}
            data['repair']['workflow_approval_original']=files.read(row['id'],original,db)[0]
        else:
            data['repair']['workflow_result_original']=files.read(row['id'],original,db)[0]
            data['repair']['workflow_result_source']=materials['result_original']
        history={'case_id':case_id,'step':step_key,'action':name,'actor':actor,'note':note,
            'at':now()}
        data.setdefault('workflow_history',[]).append(history)
        updated=participant.change(row,data,'workflow.'+body.action)
        direct=[files.read(row['id'],str(ref),db)[0] for ref in body.evidence_ids]
        return {'domain':'admin','id':row['id'],'version':updated['version'],'action':name,
            'status':updated['data']['status'],'actor':actor,'at':history['at'],'observational':False,
            'repair_id':updated['data']['repair']['id'],'before':before,'after':deepcopy(updated),
            'direct_originals':direct,'input':body.model_dump(mode='json',exclude={'key','version','confirmed'})}

def archive_repair_case(workflows,identifier):
    from core.archive_bundle import ArchiveBundle,safe_id,suffix,without_bytes
    from core.workflow_archive import stable_export,GENERIC_README
    from core.workflow_files import unpack_attachment
    from pathlib import Path
    with workflows._lock():
        summary=workflows.closeout_summary(identifier)
        if summary['blockers']:raise Conflict('维修流程尚未有效结案，请核对本轮维修、原件和资产后再下载。')
        envelope=workflows.export_case(identifier)
        row=envelope['payload']['case'];data=row['data'];binding=data['binding']
        if data['definition']['code']!=CODE or data['status']!='completed':raise Conflict('请从已结案维修流程下载。')
        with workflows.store.connect() as db:
            native=workflows.business.asset_repairs.verify(db,binding)
            workflows.business.asset_repairs.execute(db,binding,
                next(s for s in data['definition']['steps'] if s['key']=='reconcile'),
                data['materials'],identifier,'reconcile',row['data']['closed_by'],'仅导出核对，不保存新办理')
            originals={data['materials']['approval_original'],native['data']['repair']['workflow_result_original']['id']}
            files=workflows.business.asset_repairs.files(db)
            bundle=ArchiveBundle()
            bundle.json('workflow/record.json',envelope,'workflow-record')
            bundle.json('asset/'+safe_id(native['id'])+'/record.json',without_bytes(native),'repair-asset-register')
            for ref in sorted(originals):
                meta,raw=files.read(native['id'],ref,db)
                bundle.add('asset/'+safe_id(native['id'])+'/originals/'+safe_id(ref)+suffix(meta['filename']),raw,
                    'repair-original',original_id=ref,owner_id=native['id'],filename=meta['filename'])
            bundle.sources.append({'domain':'admin','kind':'asset','id':native['id'],'version':native['version'],'relationship':'repair-workflow'})
        for attachment in envelope['payload']['attachments']:
            meta,raw=unpack_attachment(attachment,identifier)
            bundle.add('workflow/originals/'+safe_id(attachment['id'])+suffix(meta['filename']),raw,
                'workflow-original',attachment_id=attachment['id'],filename=meta['filename'],material_key=meta['material_key'])
        bundle.add('README.md',(GENERIC_README+'\n本包另附本资产当前维修记录及本轮两件直接批准/结果原件，不含其他资产、人事或财务全库；不证明实际付款或维修质量。\n').encode('utf-8'),'instructions')
        bundle.add('Verify-Archive.py',Path(__file__).with_name('archive_verify.py').read_bytes(),'verification-tool')
        bundle.guard(lambda:stable_export(workflows.export_case(identifier)),stable_export(envelope))
        return bundle.finish(format='function-workflow-archive/1',domain='admin',mode=workflows.mode,
            workflow={'id':identifier,'version':row['version'],'status':'completed'},
            business={'id':binding['id'],'kind':binding['kind'],'version':binding['version'],'workflow_binding':binding},
            scope='workflow-record-and-direct-evidence',closed_at_export=True,
            professional_approval_verified=False,source_authenticity_verified=False)
