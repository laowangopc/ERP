"""Native expense commitment in the existing ERP budget, without nested writes.

ERP reads happen in a read-only snapshot before the native transaction. Inside
that transaction the exact ERP audit head is checked, then explicit attached
ERP writes and the native claim share the same rollback journal. Native SQL
continues to run on the native main schema.
"""
from copy import deepcopy
from decimal import Decimal,ROUND_DOWN,localcontext
from hashlib import sha256
import json
from uuid import uuid4

from core.attached_store import AttachedStore
from core.store import Conflict,Store,encoded
from .expense_sources import audit_head,basis as expense_basis
from .repository import PREFIX,DIMENSIONS,timestamp
from .upstream_rules import ZERO,decimal,money

KIND='expense_commitment'


def budget_basis(data,cash):
    amounts=data.get('approval')
    amounts=sorted(({'key':x['key'],'amount':money(decimal(x['amount']))} for x in amounts['amounts']),key=lambda x:x['key']) if amounts else None
    return sha256(encoded({'facts':data['facts'],'amounts':amounts,'status':data['status'],
        'cash_floor':money(decimal(cash,signed=True)) if data['status'] in {'draft','returned'} else '0.00'}).encode()).hexdigest()


def sources(row,linked,month):
    d=row['data']
    if d['status']!='reserved' or d['month']!=month or linked:return []
    return [{'source_id':row['id'],'source_version':row['version'],'source_code':d['code'],'source_kind':KIND,
        'line_id':x['id'],'source_date':d.get('budget_date',d['submitted_on']),'references':deepcopy(x['references']),
        'reserved':x['amount'],'recognized':'0.00','amount':x['amount'],'evidence_ids':[row['id']],
        'basis':'原报销申请预留；正式费用待审批或入账后以该来源替换，不重复占用' if d['source_status'] in {'submitted','approved','closed'} else '原申请退回或修改后仍有实际资金未清，保留原资金对应占用'} for x in d['lines']]


def spread(total,lines):
    """Allocate a cash floor without inventing a cent or replacing old lines."""
    remaining=decimal(total);weight=sum((decimal(x['amount']) for x in lines),ZERO);result=[]
    if remaining>weight:raise Conflict('实际付款尚未清理，原费用金额不足以保留预算依据，请先核对原资金。')
    for index,line in enumerate(lines):
        value=decimal(line['amount'])
        with localcontext() as precision:
            precision.prec=64
            amount=remaining if index==len(lines)-1 else (remaining*value/weight).quantize(Decimal('0.01'),rounding=ROUND_DOWN)
        if amount>0:result.append({**deepcopy(line),'amount':money(amount)})
        remaining-=amount;weight-=value
    if remaining:raise Conflict('未能完整保留原资金的预算占用，请先核对费用和退款。')
    return result


def native_candidates(store,tenant_id):
    if store.domain!='finance' or getattr(store,'namespace',None)!='cashbook':raise Conflict('报销预算来源类型不符，请核对工作区。')
    with store.readonly() as native:
        native.execute('BEGIN')
        native_head=audit_head(native)
        eligible={};native_bases={};count=0
        for raw in native.execute("SELECT id,data FROM records WHERE kind='reimbursement' AND json_extract(data,'$.office_schema')=1 AND json_extract(data,'$.office_owner.tenant_id')=? AND json_extract(data,'$.status') IN ('submitted','approved','closed') LIMIT 50001",(tenant_id,)):
            count+=1
            if count>50000:raise Conflict('报销预算来源较多，请先核对分期归档安排，不能使用不完整来源继续检查。')
            d=json.loads(raw['data']);eligible[raw['id']]=budget_basis(d,'0.00');native_bases[raw['id']]=expense_basis({'data':d})
        # Returned applications with actual cash remain commitments too.
        cash_rows=native.execute("SELECT r.id,json_extract(a.data,'$.amount') AS amount,json_extract(a.data,'$.direction') AS direction FROM records r JOIN records a ON a.kind='reimbursement_settlement' AND json_extract(a.data,'$.claim_id')=r.id AND json_extract(a.data,'$.status')='active' WHERE r.kind='reimbursement' AND json_extract(r.data,'$.office_schema')=1 AND json_extract(r.data,'$.office_owner.tenant_id')=? AND json_extract(r.data,'$.status') IN ('draft','returned') LIMIT 50001",(tenant_id,)).fetchall()
        if len(cash_rows)>50000:raise Conflict('报销预算来源较多，请先核对分期归档安排，不能使用不完整来源继续检查。')
        floors={}
        for raw in cash_rows:
            if raw['direction'] not in {'payment','refund_in'}:raise Conflict('历史报销资金方向无法确认，请由财务核对。')
            floors[raw['id']]=floors.get(raw['id'],ZERO)+decimal(raw['amount'])*(1 if raw['direction']=='payment' else -1)
        if any(x<0 for x in floors.values()):raise Conflict('历史报销资金归属需要财务核对，请先处理退款与原付款。')
        ids=[k for k,v in floors.items() if v>0]
        for raw in native.execute('SELECT id,data FROM records WHERE id IN (SELECT value FROM json_each(?))',(encoded(ids),)):
            d=json.loads(raw['data']);eligible[raw['id']]=budget_basis(d,money(floors[raw['id']]));native_bases[raw['id']]=expense_basis({'data':d})
    if len(eligible)>50000:raise Conflict('报销预算来源较多，请先核对分期归档安排，不能使用不完整来源继续检查。')
    return native_head,eligible,native_bases



class ExpenseBudgetBridge:
    def __init__(self,service,office):
        self.service,self.office,self.store=service,office,service.store
        if self.store.mode!=office.finance.store.mode:raise ValueError('expense budget store modes differ')

    @staticmethod
    def _require_commitment_shape(row):
        data=row.get('data') if isinstance(row,dict) else None
        required=('code','status','native_claim_id','native_claim_version','native_claim_code','native_budget_basis',
                  'native_expense_basis','native_facts_sha256','source_status','submitted_on','month','budget_date',
                  'title','references','lines','basis_lines','total','cash_floor','basis_kind','business_owner','created_by')
        if not isinstance(data,dict) or row.get('kind')!=PREFIX+KIND or any(key not in data or data.get(key) is None for key in required):
            raise Conflict('历史报销预算预留缺少原申请、金额、归属、版本或依据快照，请保留原记录并核对。')
        if data.get('status') not in {'reserved','released','cancelled'} or type(data.get('native_claim_version')) is not int:
            raise Conflict('历史报销预算预留状态或来源版本无法确认，请保留原记录并核对。')
        if data.get('basis_kind') not in {'application','cash_floor'} or not isinstance(data.get('references'),dict) or not isinstance(data.get('lines'),list) or not isinstance(data.get('basis_lines'),list):
            raise Conflict('历史报销预算预留依据、归属或明细结构无法确认，请保留原记录并核对。')
        if data['native_claim_version']<1 or not isinstance(data.get('business_owner'),dict) or not isinstance(data.get('created_by'),dict):
            raise Conflict('历史报销预算预留的申请版本或经办归属快照无法确认，请保留原记录并核对。')
        for key in ('native_budget_basis','native_expense_basis','native_facts_sha256'):
            value=str(data[key])
            if len(value)!=64:
                raise Conflict('历史报销预算预留摘要指纹不完整，请保留原记录并核对。')
            try:int(value,16)
            except ValueError:raise Conflict('历史报销预算预留摘要指纹无法确认，请保留原记录并核对。') from None
        total=decimal(data['total']);cash_floor=decimal(data['cash_floor'],signed=True)
        if total<0 or cash_floor<0 or data['status']=='reserved' and total<=0:
            raise Conflict('历史报销预算预留金额方向或状态不一致，请保留原记录并核对。')
        ids=[];line_total=ZERO
        for line in data['lines']:
            if not isinstance(line,dict) or any(key not in line for key in ('id','description','amount','references')) or not isinstance(line['references'],dict):
                raise Conflict('历史报销预算预留明细或归属快照缺失，请保留原记录并核对。')
            amount=decimal(line['amount'])
            if amount<=0 or line['id'] in ids:
                raise Conflict('历史报销预算预留明细重复或金额无效，请保留原记录并核对。')
            ids.append(line['id']);line_total+=amount
        if money(line_total)!=money(total) or data['status']=='reserved' and not data['lines']:
            raise Conflict('历史报销预算预留明细与总额不一致，请保留原记录并核对。')
        basis_ids=[]
        for line in data['basis_lines']:
            if not isinstance(line,dict) or any(key not in line for key in ('id','description','amount','references')) or not isinstance(line['references'],dict):
                raise Conflict('历史报销预算原始依据明细缺失，请保留原记录并核对。')
            amount=decimal(line['amount'])
            if amount<=0 or line['id'] in basis_ids:
                raise Conflict('历史报销预算原始依据明细重复或金额无效，请保留原记录并核对。')
            basis_ids.append(line['id'])
        if data['status']=='reserved' and not data['basis_lines']:
            raise Conflict('历史报销预算预留缺少原始依据明细，请保留原记录并核对。')
        return data

    def public(self,row,identity,*,cash_net):
        self.office.policy.read(row,identity)
        with self.store.readonly() as db:
            db.execute('BEGIN')
            raw=db.execute('SELECT * FROM records WHERE kind=? AND dedupe=?',(PREFIX+KIND,'expense-budget:'+row['id'])).fetchone()
            if not raw:return {'status':'not_checked','needs_review':row['data']['status'] not in {'draft','cancelled'}}
            record=Store.row(raw);d=record['data']
            self._require_commitment_shape(record)
            if d['tenant_id']!=identity['tenant_id']:raise Conflict('本申请预算记录的公司归属不符，请保留原单并核对。')
            linked=[Store.row(x) for x in db.execute("SELECT * FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.native_claim_id')=? AND json_extract(data,'$.status') IN ('pending','posted')",(PREFIX+'expense_accrual',identity['tenant_id'],row['id']))]
            return {'id':record['id'],'code':d['code'],'version':record['version'],'status':d['status'],'month':d['month'],'amount':d['total'],
                'reserved':d['total'] if d['status']=='reserved' and not linked else '0.00','cash_floor':d['cash_floor'],
                'references':deepcopy(d['references']),'basis_kind':d['basis_kind'],
                'accounting_replaces_reservation':bool(linked),'accounting':[{'id':x['id'],'code':x['data']['code'],'status':x['data']['status'],'amount':x['data']['total']} for x in linked],
                'accounting_total':money(sum((decimal(x['data']['total']) for x in linked),ZERO)),
                'needs_review':d.get('native_budget_basis')!=budget_basis(row['data'],cash_net) or any(x['data']['native_basis']!=expense_basis(row) for x in linked),
                'checked_at':d.get('updated_at',d['created_at'])}

    def native_candidates(self,identity):
        self.office.policy.principal(identity)
        return native_candidates(self.office.finance.store,identity['tenant_id'])

    def prepare(self,claim_id,identity):
        from .service import BusinessUnit
        native_head,eligible,native_bases=self.native_candidates(identity)
        # readonly() cannot reserve another writer before native locks begin.
        with self.store.readonly() as db:
            db.execute('BEGIN')
            unit=BusinessUnit(self.store,db,identity)
            raw=db.execute('SELECT * FROM records WHERE kind=? AND dedupe=?',(PREFIX+KIND,'expense-budget:'+claim_id)).fetchone()
            prior=Store.row(raw) if raw else None
            if prior:self._require_commitment_shape(prior)
            if prior and prior['data']['tenant_id']!=identity['tenant_id']:raise Conflict('原申请预算归属不属于当前公司，请保留记录并核对。')
            raw=db.execute("SELECT * FROM records WHERE kind='erp_business_attribution' AND dedupe=?",('attribution:reimbursement:'+claim_id,)).fetchone()
            attribution=Store.row(raw) if raw else None
            refs=deepcopy(attribution['data']['references'] if attribution else {k:None for k in DIMENSIONS})
            plans=[unit.budget_position(x) for x in unit.rows('budget',status='approved') if x['data']['purpose']=='expense']
            linked=[x for x in unit.rows('expense_accrual') if x['data']['status'] in {'pending','posted'}]
            linked_ids={x['data']['native_claim_id'] for x in linked if x['data']['native_basis']==native_bases.get(x['data']['native_claim_id'])}
            indexed={x['data']['native_claim_id'] for x in unit.rows(KIND) if self._require_commitment_shape(x) and x['data']['status']=='reserved' and x['data'].get('native_budget_basis')==eligible.get(x['data']['native_claim_id'])}
            missing=set(eligible)-linked_ids-indexed-{claim_id}
            return {'head':audit_head(db),'prior':prior,'attribution':attribution,'references':refs,
                'plans':plans,'linked':claim_id in linked_ids,'claim_id':claim_id,'tenant_id':identity['tenant_id'],
                'finance_head':native_head,'missing_others':len(missing),'linked_bases':[x['data']['native_basis'] for x in linked if x['data']['native_claim_id']==claim_id]}

    def coverage(self,identity):
        from .service import BusinessUnit
        if not set(identity['roles'])&{'ADMIN','OPERATOR','REVIEWER'}:raise Conflict('请由财务或审批人员核对存量报销预算。')
        _,required,native_bases=self.native_candidates(identity)
        with self.store.readonly() as db:
            db.execute('BEGIN');unit=BusinessUnit(self.store,db,identity)
            indexed={x['data']['native_claim_id'] for x in unit.rows(KIND) if self._require_commitment_shape(x) and x['data']['status']=='reserved' and x['data'].get('native_budget_basis')==required.get(x['data']['native_claim_id'])}
            indexed.update(x['data']['native_claim_id'] for x in unit.rows('expense_accrual') if x['data']['status'] in {'pending','posted'} and x['data']['native_basis']==native_bases.get(x['data']['native_claim_id']))
        missing=set(required)-indexed
        return {'required':len(required),'covered':len(set(required)&indexed),'missing':len(missing),'complete':not missing,'checked_at':timestamp(),
            'basis':'本公司已提交、核准、办结及仍有实际资金未清的报销；预留或正式费用来源只计一次'}

    @staticmethod
    def check_native(prepared,db):
        if audit_head(db)!=prepared['finance_head']:raise Conflict('报销或资金资料刚被更新，请刷新后重新核对预算。')

    def attribution_guard(self,db,kind,claim_id,refs):
        if kind!='reimbursement':return
        raw=db.execute('SELECT * FROM records WHERE kind=? AND dedupe=?',(PREFIX+KIND,'expense-budget:'+claim_id)).fetchone()
        if not raw:return
        current_row=Store.row(raw);self._require_commitment_shape(current_row);current=current_row['data']
        if {k:(v or {}).get('id') for k,v in current['references'].items()}=={k:(v or {}).get('id') for k,v in refs.items()}:return
        linked=db.execute("SELECT 1 FROM records WHERE kind=? AND json_extract(data,'$.native_claim_id')=? AND json_extract(data,'$.status') IN ('pending','posted') LIMIT 1",(PREFIX+'expense_accrual',claim_id)).fetchone()
        if current['status']=='reserved' or linked:
            raise Conflict('本申请已有预算预留或费用入账，请先退回申请并清理原资金或更正费用，再修改归属；原记录继续保留。')

    def facts(self,prepared,row,data,action,native,db):
        f=data['facts'];prior=prepared['prior'];old=prior['data'] if prior else None
        refs=deepcopy(old['references'] if old and old['status']=='reserved' and action not in {'submit','edit'} else prepared['references'])
        amounts={x['key']:x['amount'] for x in data['approval']['amounts']} if data.get('approval') else {x['key']:x['amount'] for x in f['lines']}
        lines=[{'id':x['key'],'description':x['description'],'amount':money(decimal(amounts[x['key']])),'references':deepcopy(refs)} for x in f['lines'] if decimal(amounts[x['key']])>0]
        cash=sum((decimal(x['data']['amount'])*(1 if x['data']['direction']=='payment' else -1) for x in native.allocations(db,claim=row['id'])),ZERO)
        if cash<0:raise Conflict('原报销退款超过付款，请核对资金归属后再变更预算。')
        budget_date=f['submitted_on'];month=budget_date[:7];basis_kind='application';basis_lines=deepcopy(lines);keep_old_refs=bool(old and old['status']=='reserved' and action not in {'submit','edit'})
        if data['status'] in {'submitted','approved','closed'} and cash>sum((decimal(x['amount']) for x in lines),ZERO):
            raise Conflict('原实际付款超过本次申请或核准金额，请先核对原资金，再重新提交或审批。')
        if data['status'] not in {'submitted','approved','closed'}:
            basis_kind='cash_floor'
            if cash:
                if old and old['lines']:
                    lines=deepcopy(old.get('basis_lines') or old['lines']);refs=deepcopy(old['references']);month=old['month'];budget_date=old.get('budget_date',old['submitted_on']);keep_old_refs=True
                elif data.get('approval_history'):
                    approval=data['approval_history'][-1];old_amounts={x['key']:x['amount'] for x in approval['amounts']}
                    lines=[{'id':x['key'],'description':x['description'],'amount':old_amounts[x['key']],'references':deepcopy(refs)} for x in approval['facts']['lines'] if decimal(old_amounts[x['key']])>0]
                    budget_date=approval['facts']['submitted_on'];month=budget_date[:7]
                basis_lines=deepcopy(lines);lines=spread(money(cash),lines)
            else:lines=[]
        total=money(sum((decimal(x['amount']) for x in lines),ZERO))
        return {'native_claim_id':row['id'],'native_claim_version':row['version']+1,'native_claim_code':f['code'],
            'native_budget_basis':budget_basis(data,money(cash)),'native_expense_basis':expense_basis({'data':data}),
            'native_facts_sha256':sha256(encoded(f).encode()).hexdigest(),'source_status':data['status'],'submitted_on':f['submitted_on'],
            'month':month,'budget_date':budget_date,'title':'报销预算 · '+f['code'],'references':refs,'lines':lines,'basis_lines':basis_lines,'total':total,
            'cash_floor':money(cash),'basis_kind':basis_kind,'status':'reserved' if decimal(total)>0 else 'released',
            'business_owner':data['office_owner']['actor'],'attribution_id':old.get('attribution_id') if keep_old_refs else prepared['attribution']['id'] if prepared['attribution'] else None,
            'attribution_version':old.get('attribution_version') if keep_old_refs else prepared['attribution']['version'] if prepared['attribution'] else None}

    @staticmethod
    def insert(participant,kind,data,identity,*,dedupe=None):
        object_id=str(uuid4());count=participant.db.execute('SELECT count(*) FROM '+participant.alias+'.records WHERE kind=? AND json_extract(data,\'$.tenant_id\')=?',(PREFIX+kind,identity['tenant_id'])).fetchone()[0]+1
        values={**deepcopy(data),'schema':'erp-business/1','tenant_id':identity['tenant_id'],'data_mode':participant.store.mode,
            'created_at':timestamp(),'created_by':deepcopy({k:identity[k] for k in ('tenant_id','username','display_name','roles')}),
            'business_owner':data.get('business_owner',identity['username']),'code':kind.upper()+'-'+str(count).zfill(7)}
        return participant.insert(object_id,PREFIX+kind,values,dedupe=dedupe)

    def apply(self,prepared,row,data,action,db,identity,native,reason):
        from .service import BusinessUnit
        if prepared['claim_id']!=row['id'] or prepared['tenant_id']!=identity['tenant_id']:raise Conflict('预算来源范围已改变，请重新提交。')
        self.office.policy.authority('reimbursement',row,action,identity,actor=identity['username'])
        if any(value!=expense_basis({'data':data}) for value in prepared['linked_bases']):
            raise Conflict('本报销已有费用入账或待入账申请，请先由财务退回、撤回或更正相关费用，再修改原报销或重新核对预算。')
        if action in {'submit','approve'} and prepared['missing_others']:
            raise Conflict('还有已提交的历史报销尚未核对预算，请由经办人或财务先在原申请执行“核对预算”，再继续提交或审批。')
        participant=AttachedStore(db,self.store)
        if audit_head(db,participant.alias)!=prepared['head']:raise Conflict('预算或归属刚被更新，请刷新申请后重试。')
        values=self.facts(prepared,row,data,action,native,db);prior=prepared['prior']
        if prior:self._require_commitment_shape(prior)
        if not prior and not data.get('submission') and values['status']=='released':
            return None  # A never-submitted private draft creates no ERP facts.
        if prior:
            if participant.get(prior['id'])!=prior:raise Conflict('原预算预留已变化，请重新核对。')
            self.insert(participant,'revision',{'subject_id':prior['id'],'subject_kind':prior['kind'],'subject_version':prior['version'],
                'snapshot':deepcopy(prior['data']),'action':'expense_'+action,'reason':reason,'actor':{k:deepcopy(identity[k]) for k in ('tenant_id','username','display_name','roles')}},identity)
            result=participant.change(prior,{**prior['data'],**values,'last_reason':reason,'updated_at':timestamp()},'expense.'+action)
        else:result=self.insert(participant,KIND,values,identity,dedupe='expense-budget:'+row['id'])
        # budget_position is a pure calculation when explicit sources are
        # supplied; native SQL is never passed to an ERP query method.
        calculator=BusinessUnit(self.store,None,identity);receipts=[]
        for plan in prepared['plans']:
            candidates=[x for x in plan['sources'] if not prior or x['source_id']!=prior['id']]
            candidates+=sources(result,prepared['linked'],plan['month'])
            budget={'id':plan['id'],'version':plan['version'],'data':{'code':plan['code'],'title':plan['title'],'month':plan['month'],'purpose':'expense','status':'approved','total':plan['limit'],
                'lines':[{'id':x['id'],'title':x['title'],'amount':x['limit'],'references':x['references']} for x in plan['lines'] if x['id']!='unallocated']}}
            position=calculator.budget_position(budget,sources=candidates)
            if position['violations']:
                detail='：'+'；'.join(position['violations']) if set(identity['roles'])&{'ADMIN','OPERATOR','REVIEWER'} else ''
                raise Conflict('报销预算不足'+detail+'。请核对归属或申请预算调整。')
            content={'budget_version':budget['version'],**{k:position[k] for k in ('limit','used','reserved','recognized','remaining','lines','sources')}}
            fingerprint=sha256(encoded(content).encode()).hexdigest()
            raw=db.execute('SELECT * FROM '+participant.alias+".records WHERE kind=? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.budget_id')=? ORDER BY rowid DESC LIMIT 1",(PREFIX+'budget_usage',identity['tenant_id'],budget['id'])).fetchone()
            previous=Store.row(raw) if raw else None
            if previous and previous['data']['fingerprint']==fingerprint:continue
            receipt=self.insert(participant,'budget_usage',{'budget_id':budget['id'],'budget_code':plan['code'],'status':'saved','cause_id':result['id'],'cause_code':result['data']['code'],
                'operation':'expense_'+action,'reason':reason,'recorded_at':timestamp(),'prior_usage_id':previous['id'] if previous else None,
                'prior_fingerprint':previous['data']['fingerprint'] if previous else None,'fingerprint':fingerprint,'snapshot':content,'basis':position['basis']},identity)
            receipts.append(receipt['id'])
        # Only this application's own figures are returned to its owner.
        return {'commitment_id':result['id'],'commitment_code':result['data']['code'],'version':result['version'],
            'month':values['month'],'amount':values['total'],'status':values['status'],'cash_floor':values['cash_floor'],
            'references':deepcopy(values['references']),'source_status':values['source_status'],'basis_kind':values['basis_kind'],
            'accounting_replaces_reservation':prepared['linked'],'usage_ids':receipts,'checked_at':timestamp(),
            'control':'按已批准费用预算检查；尚无预算时保留本申请预留，待预算批准后一并核对'}
