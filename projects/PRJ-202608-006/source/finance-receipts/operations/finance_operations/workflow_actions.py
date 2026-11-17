"""SOP checkpoints observe native finance facts; they never manufacture payments."""
from copy import deepcopy
from core.store import Conflict,Missing
from .service import digest,now

ACTION_GROUPS={
    'reimbursement':('finance.expense_review','finance.expense_approval','finance.expense_payment','finance.expense_closed'),
    'obligation':('finance.obligation_review','finance.obligation_followup','finance.obligation_settlement','finance.obligation_closed'),
    'handover':('finance.handover_review','finance.handover_delivery','finance.handover_receive','finance.handover_supplements','finance.handover_accept'),
}


class FinanceWorkflowActions:
    def __init__(self,finance):self.finance,self.lock=finance,finance.lock

    @staticmethod
    def kind(definition):
        actions=[s.get('action','record') for s in definition['steps'] if s.get('action','record')!='record']
        kinds=[kind for kind,allowed in ACTION_GROUPS.items() if actions and set(actions)<=set(allowed)]
        if len(kinds)!=1:raise ValueError('财务流程请只关联一种业务，并保留完整的核对步骤。')
        kind=kinds[0]
        if sorted(actions)!=sorted(ACTION_GROUPS[kind]) or any(s['optional'] for s in definition['steps'] if s.get('action') in actions):
            raise ValueError('财务核对步骤不能省略、重复或设为选办，请保留完整业务链。')
        return kind

    def validate_definition(self,definition):
        if any(s.get('action','record')!='record' for s in definition['steps']):self.kind(definition)

    def source(self,binding):
        if binding.get('domain')!='finance':raise Conflict('请选择财务报销或往来对象。')
        if binding['id'].startswith('handover:'):
            return self.finance.handovers.source.source(binding['id'])
        with self.finance.store.connect() as db:
            row=self.finance.store.get(binding['id'],db)
            if row['kind'] not in ACTION_GROUPS:raise Missing('未找到对应报销或往来，请从财务台账选择。')
            engine=self.finance.reimbursements if row['kind']=='reimbursement' else self.finance.obligations
            return row,engine.detail(row,db)

    def subjects(self,domain):
        if domain!='finance':return []
        with self.lock,self.finance.store.connect() as db:
            return [{'id':r['id'],'version':r['version'],'kind':r['kind'],'label':r['data']['facts']['title'],
                     'code':r['data']['facts']['code'],'status':r['data']['status']}
                    for kind in ('reimbursement','obligation') for r in self.finance.all(db,kind)] + self.finance.handovers.source.subjects()

    def binding(self,db,domain,subject_id):
        row,_=self.source({'domain':domain,'id':subject_id});f=row['data']['facts']
        return {'domain':domain,'id':row['id'],'kind':row['kind'],'version':row['version'],'label':f['title'],'code':f['code']}

    def validate_binding(self,definition,binding):
        if self.kind(definition)!=binding.get('kind'):raise Conflict('所选业务与流程不一致，请选择对应的报销或往来。')

    def verify(self,db,domain,binding):
        row,check=self.source(binding)
        if not check['closed_current']:raise Conflict('关联财务事项尚未有效办结，请先在业务台账处理后再结案。')
        return row

    @staticmethod
    def stage(action,row,check):
        d=row['data'];kind=row['kind']
        if action not in ACTION_GROUPS[kind]:raise Conflict('此步骤不属于当前财务对象，请核对流程。')
        if kind=='handover':
            from .handover_source import HandoverSource
            return HandoverSource.stage(action,row,check)
        if check['problems']:raise Conflict(check['problems'][0])
        if any(o.get('error') for o in check['originals']):raise Conflict('原件暂不可核对，请先在财务台账检查原件。')
        if not d['originals']:raise Conflict('请先在财务台账上传并核对原件。')
        if d['status'] in {'draft','returned','cancelled'}:raise Conflict('请先在财务台账完成提交或确认，退回事项须重新办理。')
        originals=[{k:v for k,v in o.items() if k in {'id','sha256','size','filename'}} for o in check['originals']]
        # detail() above has already checked the current agreement fingerprint
        # against the human-confirmed basis. Preserve that reviewed snapshot:
        # the source's observed record version may advance on reminders or
        # archival without changing the agreement. A real amendment still
        # fails detail() until the financial basis is explicitly re-reviewed.
        sources=d['basis'] if kind=='obligation' else check.get('sources',check.get('basis'))
        review={'facts':d['facts'],'sources':sources,'originals':originals}
        if action.endswith('_review'):return review
        if action=='finance.expense_approval':
            if not d.get('approval') or d['status'] not in {'approved','closed'}:raise Conflict('请先在费用报销中完成本人逐项批准。')
            return {'approval':d['approval']}
        if action=='finance.obligation_followup':
            if not d.get('followups'):raise Conflict('请先在往来台账登记实际跟进对象和结果。')
            return {'followups':d['followups']}
        if action.endswith(('_payment','_settlement')):
            if check['remaining']!='0.00' or (kind=='reimbursement' and not d.get('approval')):raise Conflict('还有未结或需退回金额，请先核对实际收付款。')
            return {'net':check['net'],'remaining':check['remaining'],'settlements':[a for a in check['settlements'] if a['data']['status']=='active']}
        if not check['closed_current']:raise Conflict('请先在财务台账核对并办结，再确认本步骤。')
        return {'closing':d['closing'],'fingerprint':check['fingerprint']}

    def inspect_case(self,data):
        binding=data.get('binding')
        if not binding:return None
        try:row,check=self.source(binding)
        except (Missing,Conflict,ValueError):
            problem='关联财务资料暂不可核对，请检查原记录或重新关联后再办理。'
            stages={s['key']:{'fingerprint':None,'snapshot':None,'problems':[problem]} for s in data['definition']['steps']}
            return {'subject':None,'fingerprint':digest([binding,'unavailable']),'stages':stages,
                    'stale_steps':[k for k,v in data['steps'].items() if v['status']!='pending'],
                    'closed_current':False,'problems':[problem]}
        stages={};stale=set()
        for step in data['definition']['steps']:
            if step.get('action','record')=='record':continue
            try:
                snapshot=self.stage(step['action'],row,check)
                state={'fingerprint':digest(snapshot),'snapshot':snapshot,'problems':[]}
            except (Conflict,Missing,ValueError) as exc:state={'fingerprint':None,'snapshot':None,'problems':[str(exc)]}
            stages[step['key']]=state
            old=data['steps'][step['key']]
            if old['status']!='pending':
                receipt=(old.get('result') or {}).get('business',{})
                if receipt.get('fingerprint')!=state['fingerprint'] or receipt.get('id')!=row['id'] or state['problems']:stale.add(step['key'])
        while True:
            children={s['key'] for s in data['definition']['steps'] if stale.intersection(s['depends_on'])}
            if children<=stale:break
            stale.update(children)
        return {'subject':{'id':row['id'],'kind':row['kind'],'code':row['data']['facts']['code'],'label':row['data']['facts']['title'],
                           'status':row['data']['status'],'net':check.get('net'),'remaining':check.get('remaining'),
                           **({'state_label':row['data']['native']['state_label'],'rounds':len(row['data']['native']['rounds'])} if row['kind']=='handover' else {})},
                'fingerprint':digest([row['id'],row['version'],check['fingerprint'],check['problems'],stages]),
                'stages':stages,'stale_steps':sorted(stale),'closed_current':data['status']=='completed' and not stale and check['closed_current'],'problems':[]}

    def execute(self,db,domain,binding,step,materials,case_id,step_key,actor,note):
        row,check=self.source(binding);snapshot=self.stage(step['action'],row,check)
        return {'domain':'finance','id':row['id'],'version':row['version'],'action':step['action'],'status':row['data']['status'],
                'actor':actor,'at':now(),'observational':True,'fingerprint':digest(snapshot),'snapshot':deepcopy(snapshot)}

    def export_snapshot(self,binding):
        row,check=self.source(binding)
        return {'kind':row['kind'],'snapshot':check,'exported_at':now()}


def linked_templates():
    from core.workflow_models import Definition
    result=[]
    for kind,code,name,keys,titles in [
        ('handover','B-02-LINKED','月度财务交接实际结果核对',['review','delivery','receive','supplements','accept'],['核对本次交付月包','核对实际交付结果','核对本次具名签收','核对退回问题与补件','核对最终接收结果']),
        ('reimbursement','B-03-LINKED','费用报销实际结果核对',['review','approve','payment','archive'],['核对报销明细与原件','核对本人批准结果','核对实际付款与退款','核对报销办结材料']),
        ('obligation','B-04-LINKED','往来结算实际结果核对',['review','follow','settle','archive'],['核对已确认往来','核对实际跟进结果','核对分期与实际结算','核对往来结清结果'])]:
        definition=Definition(code=code,name=name,purpose='以实际台账和原件证明办理结果，不能以流程勾选代替资金或批准。',materials=[],steps=[
            {'key':key,'title':titles[i],'instructions':'先在关联业务中办理，再返回核对实际结果；流程确认不会执行付款。',
             'depends_on':[keys[i-1]] if i else [],'action':ACTION_GROUPS[kind][i],'due_days':3*(i+1)} for i,key in enumerate(keys)])
        result.append({'domain':'finance','definition':definition.model_dump(mode='json'),'status':'suggested','subject_kind':kind})
    return result
