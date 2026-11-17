"""Observe native contract facts; confirming a workflow never performs a contract."""
import base64
from copy import deepcopy
from hashlib import sha256
from core.archive_bundle import without_bytes, safe_id, suffix, MAX_ARCHIVE_RECORDS
from core.store import Conflict, Missing, encoded
from core.workflows import timestamp
from core.legal_workflow_resolution import resolution_snapshot, collect_workflow_resolutions

ACTIONS=('legal.contract_review','legal.contract_plan','legal.contract_performance','legal.contract_archive')

def digest(value):return sha256(encoded(value).encode('utf-8')).hexdigest()


class LegalWorkflowActions:
    def __init__(self,legal):
        self.legal=legal
        self.milestones=legal.milestones
        self.lock=self.milestones.lock
        from core.legal_document_workflow_actions import DocumentWorkflowActions
        self.documents=DocumentWorkflowActions(legal)
        from core.legal_review_workflow import LegalReviewWorkflow
        self.reviews=LegalReviewWorkflow(legal)

    @staticmethod
    def validate_definition(definition):
        from core.legal_review_workflow import CODE as REVIEW_CODE, ACTIONS as REVIEW_ACTIONS, validate_definition as validate_review
        if definition.get('code') == REVIEW_CODE or any(s.get('action') in REVIEW_ACTIONS for s in definition['steps']):
            return validate_review(definition)
        from core.legal_document_workflow_actions import ACTIONS as DOCUMENT_ACTIONS, validate_definition
        if any(s.get('action') in DOCUMENT_ACTIONS for s in definition['steps']):
            return validate_definition(definition)
        steps=[s for s in definition['steps'] if s.get('action','record')!='record']
        if not steps:return
        if sorted(s['action'] for s in steps)!=sorted(ACTIONS) or any(s['optional'] for s in steps):
            raise ValueError('合同流程须保留原件、计划、逐项结果和归档四个必办核对步骤。')
        graph={s['key']:s['depends_on'] for s in definition['steps']}
        def ancestors(key):
            result=set(graph[key]);pending=list(result)
            while pending:
                parent=pending.pop()
                for key in graph[parent]:
                    if key not in result:result.add(key);pending.append(key)
            return result
        by_action={s['action']:s['key'] for s in steps}
        for previous,current in zip(ACTIONS,ACTIONS[1:]):
            if by_action[previous] not in ancestors(by_action[current]):
                raise ValueError('合同核对请按原件、计划、逐项结果、归档的先后顺序办理。')

    def source(self,binding):
        if binding.get('domain')!='legal' or binding.get('kind','contract')!='contract':
            raise Conflict('请从法务台账选择合同，不可关联其他职能资料。')
        with self.lock,self.legal.store.connect() as db:
            row=self.milestones.contract(binding['id'],db)
            problems=[]
            try:self.milestones.source(row)
            except Conflict as exc:problems.append(str(exc))
            originals=self.milestones.evidence.metadata(row,db)
            problems.extend(o['error'] for o in originals if o.get('error'))
            check={'contract':without_bytes(row),'originals':originals,'problems':problems,
                   'performance_problems':self.milestones.problems(row,db)}
            try:
                check['resolution_graph'],check['resolution_problems']=resolution_snapshot(self.legal,row,db)
            except (Conflict,Missing,ValueError) as exc:
                check['resolution_graph']=None;check['resolution_problems']=[str(exc)]
                problems.append(str(exc))
            check['closed_current']=bool(row['data'].get('obligations')) and row['data']['status']=='archived' and not problems and not check['performance_problems'] and not check['resolution_problems']
            check['fingerprint']=digest(check)
            return row,check

    def subjects(self,domain):
        if domain!='legal':return []
        with self.lock:
            return [{'id':r['id'],'version':r['version'],'kind':'contract','label':r['data']['fields']['title'],
                     'code':r['id'][:8],'status':r['data']['status']}
                    for r in self.legal.store.list('contract') if r['data']['status'] in {'active','completed','archived'}] + self.documents.subjects(domain) + self.reviews.subjects(domain)

    def binding(self,db,domain,subject_id):
        if subject_id.startswith('review:'):
            return self.reviews.binding(db,domain,subject_id)
        if subject_id.startswith('document:'):
            return self.documents.binding(db,domain,subject_id)
        row,_=self.source({'domain':domain,'id':subject_id})
        if row['data']['status'] not in {'active','completed','archived'}:
            raise Conflict('请先核对合同；被替代的旧版本不能作为当前办理对象。')
        return {'domain':'legal','kind':'contract','id':row['id'],'version':row['version'],
                'label':row['data']['fields']['title'],'code':row['id'][:8]}

    def validate_binding(self,definition,binding):
        if binding.get('kind')=='contract_review' or definition.get('code')=='B-05-LINKED':
            return self.reviews.validate_binding(definition,binding)
        if binding.get('kind')=='contract_document':
            return self.documents.validate_binding(definition,binding)
        self.validate_definition(definition)
        if not any(s.get('action') in ACTIONS for s in definition['steps']) or binding['kind']!='contract':
            raise Conflict('请使用合同实际结果核对模板关联合同。')

    @staticmethod
    def stage(action,row,check):
        d=row['data']
        if action not in ACTIONS:raise Conflict('此步骤不属于合同履约核对，请检查流程模板。')
        if check['problems']:raise Conflict(check['problems'][0])
        if d['status'] not in {'active','completed','archived'}:
            raise Conflict('合同尚未确认或已被替代，请核对当前有效版本。')
        if not d.get('source_document') and not d.get('originals'):
            raise Conflict('请先在合同履约清单上传原件依据，再返回核对。')
        if action==ACTIONS[0]:
            return {'fields':d['fields'],'source_sha256':d['source_sha256'],
                    'document':without_bytes(d.get('source_document')),'originals':check['originals']}
        items=d.get('obligations')
        if not items:raise Conflict('请先在合同中建立完整履约清单，不以单项备注代替。')
        if action==ACTIONS[1]:
            return {'items':[{'id':i['id'],'terms':i['terms'],'agreements':[h for h in i['history'] if h['action'] in {'confirmed','added','amended'}]} for i in items]}
        if check['performance_problems']:raise Conflict(check['performance_problems'][0])
        if action==ACTIONS[2]:
            return {'items':[{'id':i['id'],'terms':i['terms'],'status':i['status'],'result':i['result']} for i in items]}
        if not check['closed_current']:raise Conflict('请先在合同台账核对全部履约结果并完成归档。')
        result={'result':d.get('result'),'archive_note':d.get('archive_note'),
                'contract_history':d['obligation_history'],'status':d['status']}
        if check['resolution_graph']['records']:
            result['resolution_graph']=check['resolution_graph']
        return result

    def inspect_case(self,data):
        binding=data.get('binding')
        if not binding:return None
        if binding.get('kind')=='contract_review':return self.reviews.inspect_case(data)
        if binding.get('kind')=='contract_document':return self.documents.inspect_case(data)
        try:row,check=self.source(binding)
        except (Missing,Conflict,ValueError):
            problem='关联合同暂不可核对，请检查原记录或重新关联后再办理。'
            return {'subject':None,'fingerprint':digest([binding,'unavailable']),
                    'stages':{s['key']:{'fingerprint':None,'snapshot':None,'problems':[problem]} for s in data['definition']['steps']},
                    'stale_steps':[k for k,v in data['steps'].items() if v['status']!='pending'],
                    'closed_current':False,'problems':[problem]}
        stages={};stale=set()
        for step in data['definition']['steps']:
            if step.get('action','record')=='record':continue
            try:
                snapshot=self.stage(step['action'],row,check)
                state={'fingerprint':digest(snapshot),'snapshot':snapshot,'problems':[]}
            except (Conflict,Missing,ValueError) as exc:
                state={'fingerprint':None,'snapshot':None,'problems':[str(exc)]}
            stages[step['key']]=state;old=data['steps'][step['key']]
            if old['status']!='pending':
                result=(old.get('result') or {}).get('business',{})
                if result.get('fingerprint')!=state['fingerprint'] or result.get('id')!=row['id'] or state['problems']:stale.add(step['key'])
        while True:
            children={s['key'] for s in data['definition']['steps'] if stale.intersection(s['depends_on'])}
            if children<=stale:break
            stale.update(children)
        items=row['data'].get('obligations',[])
        return {'subject':{'id':row['id'],'kind':'contract','code':row['id'][:8],'label':row['data']['fields']['title'],
                           'status':row['data']['status'],'total':len(items),
                           **{state:sum(i['status']==state for i in items) for state in ('pending','completed','waived')}},
                'fingerprint':digest([row['id'],row['version'],check['fingerprint'],stages]),'stages':stages,
                'stale_steps':sorted(stale),'problems':check['problems'],
                'closed_current':data['status']=='completed' and not stale and check['closed_current']}

    def execute(self,db,domain,binding,step,materials,case_id,step_key,actor,note):
        if binding.get('kind')=='contract_review':
            return self.reviews.execute(db,domain,binding,step,materials,case_id,step_key,actor,note)
        if binding.get('kind')=='contract_document':
            return self.documents.execute(db,domain,binding,step,materials,case_id,step_key,actor,note)
        row,check=self.source(binding);snapshot=self.stage(step['action'],row,check)
        return {'domain':'legal','id':row['id'],'version':row['version'],'action':step['action'],
                'status':row['data']['status'],'actor':actor,'at':timestamp(),'observational':True,
                'fingerprint':digest(snapshot),'snapshot':deepcopy(snapshot)}

    def verify(self,db,domain,binding):
        if binding.get('kind')=='contract_review':return self.reviews.verify(db,domain,binding)
        if binding.get('kind')=='contract_document':return self.documents.verify(db,domain,binding)
        row,check=self.source(binding);self.stage(ACTIONS[-1],row,check)
        return row

    def export_snapshot(self,binding):
        if binding.get('kind')=='contract_review':return self.reviews.export_snapshot(binding)
        if binding.get('kind')=='contract_document':return self.documents.export_snapshot(binding)
        _,check=self.source(binding)
        return {'kind':'contract','snapshot':check,'exported_at':timestamp()}

    def collect(self,bundle,binding,relationship='current-binding',seen=None):
        if binding.get('kind')=='contract_review':return self.reviews.collect(bundle,binding,relationship,seen)
        if binding.get('kind')=='contract_document':return self.documents.collect(bundle,binding,relationship,seen)
        seen=set() if seen is None else seen
        identifier=safe_id(binding['id'])
        if identifier in seen:raise Conflict('合同版本链出现重复，请检查历史关联。')
        if len(seen)>=MAX_ARCHIVE_RECORDS:raise Conflict('合同历史过多，请联系维护人员分包归档。')
        seen.add(identifier)
        row,check=self.source(binding)
        if check['problems']:raise Conflict('合同历史原件不完整，请检查原记录再下载。')
        prefix='contracts/'+identifier+'/';data=row['data']
        bundle.json(prefix+'record.json',without_bytes(row),'contract-history',relationship=relationship)
        bundle.add(prefix+'source.txt',data['source'].encode('utf-8'),'source-text')
        if data.get('source_document'):
            doc=data['source_document'];bundle.add(prefix+'original'+suffix(doc['filename']),base64.b64decode(doc['content_base64'],validate=True),'contract-original',filename=doc['filename'])
        with self.legal.store.connect() as db:
            collect_workflow_resolutions(self.legal,row,db,bundle,current=relationship=='current-binding')
            for ref in data.get('originals',[]):
                meta,raw=self.milestones.evidence.read(identifier,ref,db)
                bundle.add(prefix+'originals/'+safe_id(ref)+suffix(meta['filename']),raw,'obligation-original',filename=meta['filename'])
            events=[dict(e) for e in db.execute('SELECT * FROM events WHERE object_id=? ORDER BY seq',(identifier,))]
            bundle.json(prefix+'events.json',events,'contract-audit')
        bundle.guard(lambda b=deepcopy(binding): self.source(b)[1],check)
        bundle.sources.append({'domain':'legal','kind':'contract','id':identifier,'version':row['version'],'relationship':relationship})
        if self.milestones.financial:self.milestones.financial.collect(bundle,row)
        if data.get('previous_id'):
            self.collect(bundle,{'domain':'legal','kind':'contract','id':data['previous_id']},'previous-contract-version',seen)


def linked_templates():
    from core.workflow_models import Definition
    keys=('review','plan','perform','archive')
    titles=('核对合同与原件','核对逐项履约计划','核对每项办理结果','核对合同归档结果')
    definition=Definition(code='B-06-LINKED',name='合同履约实际结果核对',
        purpose='对照合同清单和原件核对实际结果，不代替签署、付款、续约或专业判断。',materials=[],steps=[
            {'key':key,'title':titles[i],'instructions':'在合同履约清单办理并保存依据，再返回确认本步结果。',
             'depends_on':[keys[i-1]] if i else [],'action':ACTIONS[i],'due_days':3*(i+1)} for i,key in enumerate(keys)])
    from core.legal_document_workflow_actions import linked_template
    from core.legal_review_workflow import linked_template as review_template
    return [{'domain':'legal','definition':definition.model_dump(mode='json'),'status':'suggested','subject_kind':'contract'},linked_template(),review_template()]
