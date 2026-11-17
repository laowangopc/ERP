"""B-08 read-only native HR observations, never professional or business approval."""
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from uuid import UUID
from zipfile import ZipFile
import json

from fastapi import HTTPException
from people_domain.workflow_actions import PeopleWorkflowActions
from core.archive_bundle import ArchiveBundle, safe_id, suffix
from core.store import Conflict, Missing, encoded
from core.workflow_files import unpack_attachment
from core.workflow_models import Definition
from core.workflows import timestamp

KINDS = ('probation', 'assignment', 'labor')
STEPS = ('prepare', 'decision', 'effective', 'follow')
CODES = {'B-08-' + kind.upper(): kind for kind in KINDS}
ACTIONS = {'people.lifecycle_' + key for key in STEPS}
ERRORS = (Conflict, Missing, HTTPException, ValueError, KeyError, TypeError, AttributeError)


def digest(value): return sha256(encoded(value).encode('utf-8')).hexdigest()


def linked_definition(kind):
    name = {'probation':'转正或试用期决定', 'assignment':'任职变更', 'labor':'劳动合同续签'}[kind]
    hints = [
        '先在原员工或劳动合同台账保存本次材料，核对办理对象与原件；这里只登记核对依据。',
        '本人须在原台账登记实际批准或续签结果，再回这里核对决定、日期和原件；不会代替批准或签署。',
        '核对原台账中已生效的决定；未来、取消、阻塞或未完成签署的记录不能以文字说明代替。',
        '检查原业务提醒已关闭或按新的试用期、劳动合同日期安排；资料变化须退回相关步骤重核。',
    ]
    if kind=='labor':
        hints[2]='核对新旧合同的续签登记、约定期间与已签文件。这里只核对登记结果，不表示新合同期间已经开始，也不判断法律效力。'
    return Definition(code='B-08-' + kind.upper(), name=name+'全过程核对',
        purpose='关联原生'+name+'记录，核对材料、实际决定、生效结果和后续提醒。只保存本人核对，不执行批准、变更、签署、付款或专业判断。',
        materials=[], steps=[dict(key=key, title=['核对本次材料','核对实际决定','核对续签登记结果' if kind=='labor' else '核对生效结果','核对后续提醒'][i],
            instructions=hints[i], depends_on=[STEPS[i-1]] if i else [], action='people.lifecycle_'+key,
            due_days=[1,3,5,7][i]) for i,key in enumerate(STEPS)])


def linked_templates():
    return [dict(domain='people', definition=linked_definition(kind).model_dump(mode='json'),
        status='suggested', subject_kind='people_lifecycle', lifecycle_kind=kind) for kind in KINDS]


class PeopleLifecycleActions(PeopleWorkflowActions):
    def original(self,domain,owner,identifier,db):
        if domain=='people':return self.service.employment.original(owner,identifier,db)
        with self.service.labor_contracts.legal.store.connect() as legal_db:
            return self.service.labor_contracts.legal.milestones.evidence.read(owner,identifier,legal_db)

    def lifecycle_subjects(self):
        with self.lock, self.service.people.connect() as db:
            employees = [self.service.people.row(r) for r in db.execute("SELECT * FROM records WHERE kind='employee' ORDER BY rowid")]
            result = []
            def add(kind, identifier, person, status, extra=''):
                result.append(dict(id=kind+':'+identifier, kind='people_lifecycle', lifecycle_kind=kind,
                    version=person['version'], label=person['data']['name']+extra, code=person['data']['code'],
                    status=status, status_label={'applied':'已生效','scheduled':'待生效','pending':'待决定','renewed':'已续签','current':'待续签'}.get(status,'待核对')))
            for person in employees:
                if person['data']['status'] == 'active':
                    add('probation', person['id'], person,
                        'applied' if person['data'].get('employment_history') and any(e['kind'].startswith('probation.') for e in person['data']['employment_history']) else 'pending')
                for event in person['data'].get('employment_history', []):
                    if event['kind']=='assignment' and event['status'] in {'scheduled','applied'}:
                        add('assignment', event['id'], person, event['status'], ' · '+event['effective_on'])
            for raw in db.execute("SELECT * FROM records WHERE kind='labor_contract' ORDER BY rowid"):
                row=self.service.people.row(raw)
                if row['data']['status'] in {'current','renewed'}:
                    person=self.service.employment.employee(row['data']['employee_id'], db)
                    add('labor',row['id'],person,row['data']['status'],' · '+row['data']['end_on'])
            return result

    @staticmethod
    def linked(definition):
        return definition['code'] in CODES or any(s.get('action') in ACTIONS for s in definition['steps'])

    def validate_definition(self, definition):
        if not self.linked(definition): return
        kind=CODES.get(definition['code'])
        if kind is None or definition['materials']:
            raise ValueError('人力办理核对须选择对应原生事项，不用手填文字代替台账。')
        actual={s['key']:s for s in definition['steps']}
        if set(actual)!=set(STEPS): raise ValueError('请保留材料、决定、生效与后续提醒四步。')
        for step in linked_definition(kind).model_dump(mode='json')['steps']:
            if any(actual[step['key']].get(k)!=step.get(k) for k in ('action','depends_on','materials','optional','when','action_input')):
                raise ValueError('人力核对顺序、必办步骤和动作不能改变；可以调整说明和核对期限。')

    def validate_binding(self, definition, binding):
        if self.linked(definition):
            if binding.get('kind')!='people_lifecycle' or binding.get('subtype')!=CODES.get(definition['code']):
                raise Conflict('请选择与本次转正、任职变更或续签流程相符的原生事项。')
        elif binding.get('kind')=='people_lifecycle':
            raise Conflict('此事项只能用于对应的人力全过程核对，不能代替入职或离职员工。')

    def binding(self, db, domain, subject_id):
        if domain!='people' or ':' not in subject_id: return super().binding(db,domain,subject_id)
        try:
            kind,identifier=subject_id.split(':'); identifier=str(UUID(identifier)); assert kind in KINDS
        except (ValueError,AssertionError,TypeError): raise Conflict('请选择实际人力办理事项，不能使用外部路径或文字编号。') from None
        binding=dict(domain='people',kind='people_lifecycle',subtype=kind,id=identifier,selection=kind+':'+identifier)
        with self.service.people.connect() as native_db:
            native,_=self.native(binding,native_db)
        binding.update(version=native['version'],label=native['data']['name'],code=native['data']['code'])
        return binding

    def native(self,binding,db):
        kind,identifier=binding['subtype'],binding['id'];store=self.service.people
        labor=None
        if kind=='probation':
            person=self.service.employment.employee(identifier,db)
            events=[e for e in person['data'].get('employment_history',[]) if e['kind'].startswith('probation.')]
            event=deepcopy(events[-1]) if events else None
        elif kind=='assignment':
            persons=[store.row(r) for r in db.execute("SELECT * FROM records WHERE kind='employee'")]
            owners=[(p,e) for p in persons for e in p['data'].get('employment_history',[]) if e['id']==identifier and e['kind']=='assignment']
            if len(owners)!=1: raise Conflict('任职变更记录无法唯一关联员工，请核对原台账。')
            person,root=owners[0];event=deepcopy(root);corrections=[]
            for correction in person['data'].get('employment_history',[]):
                if correction['kind']=='assignment.correction' and correction['target_event_id']==root['id']:
                    prior=corrections[-1] if corrections else root
                    if (correction['expected_event_id']!=prior['id'] or correction['target_snapshot_sha256']!=digest(root)
                            or correction['previous_snapshot_sha256']!=digest(prior)):
                        raise Conflict('任职更正链与原办理依据不一致，请回原员工核对。')
                    corrections.append(deepcopy(correction))
            event=dict(root=deepcopy(root),corrections=corrections,latest=deepcopy(corrections[-1] if corrections else root))
        elif kind=='labor':
            previous=self.service.labor_contracts._record(identifier,db)
            person=self.service.employment.employee(previous['data']['employee_id'],db)
            next_id=previous['data'].get('renewed_by')
            following=self.service.labor_contracts._record(next_id,db) if next_id else None
            if following and (following['data']['previous_id']!=previous['id'] or following['data']['employee_id']!=person['id']):
                raise Conflict('劳动合同续签链不属于本员工或与前份合同不一致。')
            labor=[deepcopy(previous),deepcopy(following)]
            event=None
        else: raise Conflict('此关联事项不是人力办理记录。')
        selected=dict(kind=kind,employee=dict(id=person['id'],name=person['data']['name'],code=person['data']['code'],start=person['data']['start']),
            event=event,labor=labor,originals=[])
        refs=set()
        if kind=='labor':
            for row in labor:
                if row is None:continue
                check=self.service.labor_contracts._source_check(row,db)
                if not check['current']: raise Conflict('劳动合同原签署依据已变化，请回法务与劳动合同台账重新核对。')
                refs.update(('legal',row['data']['legal']['id'],ref['id']) for ref in row['data']['legal']['originals'])
        elif kind=='assignment':
            refs.update(('people',person['id'],ref) for e in [event['root'],*event['corrections']] for ref in e['evidence_ids'])
        else:
            refs.update(('people',person['id'],ref) for ref in (event['evidence_ids'] if event else person['data'].get('originals',[])))
        for domain,owner,ref in sorted(refs):
            meta,_=self.original(domain,owner,ref,db)
            selected['originals'].append(dict(domain=domain,owner_id=owner,**{k:meta[k] for k in ('id','sha256','size','filename','mime')}))
        if not selected['originals']: raise Conflict('本次办理没有可核对的原件，请先在原台账保存本次材料。')
        return person,selected

    def reminders(self,selected,db):
        kind=selected['kind'];native=self.service.labor_contracts if kind=='labor' else self.service.employment
        identifiers=([r['id'] for r in selected['labor'] if r] if kind=='labor' else [selected['employee']['id']])
        source_type=native.reminder_source_type;kind_name=native.reminder_kind
        sources={r['id']:r['data'] for r in native.reminder_sources(db) if r['id'] in identifiers}
        result=[]
        keys=['expiry','source'] if kind=='labor' else ['probation'] if kind=='probation' else ['assignment_'+selected['event']['root']['id']]
        for identifier in identifiers:
            for key in keys:
                source=sources[identifier]['steps'][key]
                epoch=[source['due'],len(source.get('history',[])),0]
                if 'cycle' in source:epoch.append(source['cycle'])
                rows=[self.service.people.row(r) for r in db.execute(
                    "SELECT * FROM records WHERE kind=? AND json_extract(data,'$.case_id')=? AND json_extract(data,'$.step')=?",
                    (kind_name,identifier,key))]
                if len(rows)>1:raise Conflict('后续提醒出现重复关联，请检查原提醒记录。')
                row=rows[0] if rows else None;pending=source['status']=='pending'
                if (pending and not row) or (row and (row['data']['source_epoch']!=epoch or row['data']['source_type']!=source_type
                        or row['data']['due']!=source['due'] or row['data']['status'] not in ({'open','scheduled','snoozed'} if pending else {'closed'}))):
                    raise Conflict('后续提醒尚未按实际结果更新，请先在提醒页刷新并核对关闭或新日期。')
                result.append(dict(source_type=source_type,source_id=identifier,step=key,due=source['due'],pending=pending,
                    source_epoch=epoch,record_id=row['id'] if row else None,status=row['data']['status'] if row else 'not-issued'))
        return result

    def stage(self,key,selected,db):
        kind=selected['kind'];event=selected['event']
        basis=deepcopy(selected)
        if kind=='labor':
            old,new=selected['labor']
            if key!='prepare' and (old['data']['status']!='renewed' or not new or new['data']['status']!='current'):
                raise Conflict('请先在原劳动合同台账登记实际续签，不能以文字说明代替签署与续签链。')
        elif key!='prepare':
            chosen=event['latest'] if kind=='assignment' else event
            if not chosen or chosen['status'] not in {'applied','scheduled'} or not chosen.get('approval_reference') or not chosen.get('actor'):
                raise Conflict('请先在原员工台账登记本次实际决定和批准依据；撤销或阻塞记录不能结案。')
            if kind=='probation' and (not chosen.get('evaluation') or chosen['kind']=='probation.extend' and not chosen.get('compliance_reference')):
                raise Conflict('试用期评估或延长核对依据不完整，请回原员工台账核对。')
            if key in {'effective','follow'} and (chosen['status']!='applied' or chosen['effective_on']>self.service.today().isoformat()):
                raise Conflict('任职或试用期决定尚未实际生效，请先核对原台账结果与日期。')
        if key=='follow':basis['reminders']=self.reminders(selected,db)
        return basis

    @staticmethod
    def problem(exc):
        return str(exc) if isinstance(exc,(Conflict,Missing)) else '人力办理资料暂不能核对，请检查原员工、劳动合同与原件。'

    def inspect_case(self,data):
        if not self.linked(data['definition']):return None
        binding=data.get('binding');stages={};stale=set();person=None
        with self.lock,self.service.people.connect() as db:
            try:
                if not binding:raise Conflict('请先选择本次实际人力办理事项。')
                self.validate_binding(data['definition'],binding);person,selected=self.native(binding,db)
            except ERRORS as exc:
                problem=self.problem(exc)
                return dict(subject=None,fingerprint=digest([binding,problem]),
                    stages={key:dict(fingerprint=None,snapshot=None,problems=[problem]) for key in STEPS},
                    stale_steps=[key for key,state in data['steps'].items() if state['status']!='pending'],
                    current=False,closed_current=False,problems=[problem])
            for step in data['definition']['steps']:
                key=step['key']
                try:
                    snapshot=self.stage(key,selected,db);state=dict(fingerprint=digest(snapshot),snapshot=snapshot,problems=[])
                except ERRORS as exc:state=dict(fingerprint=None,snapshot=None,problems=[self.problem(exc)])
                stages[key]=state;old=data['steps'][key]
                if old['status']!='pending':
                    proof=(old.get('result') or {}).get('business',{})
                    if (proof.get('id')!=binding['id'] or proof.get('action')!=step['action'] or proof.get('observational') is not True
                            or state['problems'] or proof.get('fingerprint')!=state['fingerprint'] or proof.get('snapshot')!=state['snapshot']):stale.add(key)
        while True:
            children={s['key'] for s in data['definition']['steps'] if stale.intersection(s['depends_on'])}
            if children<=stale:break
            stale.update(children)
        current=not stale and all(not v['problems'] for v in stages.values())
        return dict(subject=dict(id=binding['id'],kind='people_lifecycle',lifecycle_kind=binding['subtype'],
            employee_id=person['id'],label=person['data']['name'],code=person['data']['code']),
            fingerprint=digest([binding['id'],binding['subtype'],stages]),stages=stages,stale_steps=sorted(stale),
            problems=[],current=current,closed_current=data['status']=='completed' and current and all(data['steps'][k]['status']=='done' for k in STEPS))

    def execute(self,db,domain,binding,step,materials,case_id,step_key,actor,note):
        if step.get('action') not in ACTIONS:return super().execute(db,domain,binding,step,materials,case_id,step_key,actor,note)
        if domain!='people' or binding.get('kind')!='people_lifecycle':raise Conflict('请核对人力办理对象。')
        with self.service.people.connect() as native_db:
            person,selected=self.native(binding,native_db);snapshot=self.stage(step_key,selected,native_db)
            proof=dict(domain='people',id=binding['id'],version=person['version'],action=step['action'],
                actor=actor,at=timestamp(),observational=True,fingerprint=digest(snapshot),snapshot=snapshot)
            from core.people_lifecycle_history import retain_observation
            proof['retained_snapshot']=retain_observation(self,db,case_id,binding,step_key,proof,note,native_db)
        return proof

    def verify(self,db,domain,binding):
        if binding.get('kind')!='people_lifecycle':return super().verify(db,domain,binding)
        if domain!='people':raise Conflict('此事项不属于当前人力职能。')
        with self.service.people.connect() as native_db:
            person,selected=self.native(binding,native_db);self.stage('follow',selected,native_db);return person

    def export_snapshot(self,binding):
        if binding.get('kind')!='people_lifecycle':return None
        with self.lock,self.service.people.connect() as db:
            _,selected=self.native(binding,db)
            return dict(kind='people_lifecycle',snapshot=selected)


README='''# 人力办理核对材料包
保存本次流程、原生转正/试用期、任职或劳动合同续签引用以及直接办理原件；不包含员工完整私密档案、全部工资记录或法务合同全生命周期。
这里只登记本人核对，不批准转正、不修改岗位、不签署合同、不付款，也不作专业判断。原件完整性和关联校验不证明批准权限、法律有效性或真实签署。
曾改选的对象保留历史引用；本包当前原生材料仅覆盖当前选择。资料变化后旧下载不会被撤回，再交接前应回工作台重核。仅交给有权接收个人资料的人。
使用可信工作台提供的 Verify-Archive.py 只读核验；不要执行来源不明 ZIP 中自带的程序。
'''


def archive_lifecycle_case(engine,identifier):
    from core.workflow_archive import stable_export
    with engine._lock():
        envelope=engine.export_case(identifier);row=envelope['payload']['case'];data=row['data']
        if data['definition']['code'] not in CODES or data['status']!='completed' or not row.get('business_check',{}).get('closed_current'):
            raise Conflict('人力办理尚未有效结案，请先核对实际决定、生效与后续提醒。')
        selected=engine.business.export_snapshot(data['binding'])['snapshot']
        bundle=ArchiveBundle();bundle.json('workflow/record.json',envelope,'workflow-record')
        bundle.json('lifecycle/current.json',selected,'people-lifecycle-native-snapshot')
        for attachment in envelope['payload']['attachments']:
            meta,raw=unpack_attachment(attachment,identifier)
            bundle.add('workflow/originals/'+safe_id(attachment['id'])+suffix(meta['filename']),raw,'workflow-original',
                attachment_id=attachment['id'],filename=meta['filename'],mime=meta['mime'],material_key=meta['material_key'])
        with engine.business.service.people.connect() as db:
            for ref in selected['originals']:
                meta,raw=engine.business.original(ref['domain'],ref['owner_id'],ref['id'],db)
                if any(meta[k]!=ref[k] for k in ('id','sha256','size','filename','mime')):raise Conflict('人力办理原件在归档时变化，请重新核对。')
                bundle.add('lifecycle/originals/'+ref['domain']+'/'+safe_id(ref['id'])+suffix(ref['filename']),raw,'source-original',
                    id=ref['id'],owner_id=ref['owner_id'],domain=ref['domain'],filename=ref['filename'],mime=ref['mime'])
        bundle.add('README.md',README.encode('utf-8'),'instructions')
        bundle.add('Verify-Archive.py',Path(__file__).with_name('people_lifecycle_archive_verify.py').read_bytes(),'verification-tool')
        bundle.guard(lambda:stable_export(engine.export_case(identifier)),stable_export(envelope))
        bundle.guard(lambda:engine.business.export_snapshot(data['binding'])['snapshot'],selected)
        bundle.sources=[dict(domain='people',kind='workflow_case',id=identifier,version=row['version'])]
        binding=data['binding']
        raw=bundle.finish(format='function-workflow-archive/1',domain='people',mode=engine.mode,
            workflow=dict(id=identifier,version=row['version'],status='completed'),
            business=dict(id=binding['id'],kind=binding['kind'],version=binding['version'],workflow_binding=binding),
            lifecycle_kind=binding['subtype'],scope='workflow-record-and-direct-evidence',closed_at_export=True,
            source_authenticity_verified=False,professional_approval_verified=False)
        from core.people_lifecycle_archive_verify import verify
        verify(BytesIO(raw));return raw
