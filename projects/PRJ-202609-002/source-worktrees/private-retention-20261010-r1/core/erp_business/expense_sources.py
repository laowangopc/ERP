"""Read native approved expenses before the ERP write transaction.

Native validation runs against its own main database. The write subsequently
attaches that exact database and checks its audit head and source version, so
native SQL is never accidentally run against the ERP tables. Receipt sources
are rechecked at write guards without opening a nested cashbook transaction.
"""
from copy import deepcopy
from hashlib import sha256

from core.attached_store import AttachedStore
from core.erp_office_policy import owner
from core.store import Conflict, Missing, encoded
from .repository import identifier, text


EXPENSE_DOCUMENTS={'expense_accrual','expense_settlement'}
NATIVE_POSTING_KIND='erp_expense_posting'
NATIVE_ACCRUAL_KIND='erp_expense_accrual'


def expense_binding_shape(row,kind,*,strict=False):
    data=row.get('data') if isinstance(row,dict) else None
    if kind==NATIVE_ACCRUAL_KIND:
        required=('claim_id','claim_version','basis','amount','tenant_id','active','document_id','document_code','journal_id','history')
    elif kind==NATIVE_POSTING_KIND:
        required=('allocation_id','claim_id','tenant_id','active','document_id','document_code','journal_id','history')
    else:
        raise ValueError('unknown expense binding kind')
    missing=not isinstance(data,dict) or row.get('kind')!=kind or any(data.get(key) is None for key in required)
    invalid=(not missing and (type(data.get('active')) is not bool or not isinstance(data.get('history'),list)
        or kind==NATIVE_ACCRUAL_KIND and type(data.get('claim_version')) is not int))
    if missing or invalid:
        if strict:raise Conflict('报销原生绑定缺少原申请、来源凭证或历史关系，请保留原记录并重新核对。')
        return False
    return True


def posting_binding(db,allocation_id,alias=None):
    table=(alias+'.' if alias else '')+'records'
    raw=db.execute('SELECT * FROM '+table+' WHERE kind=? AND dedupe=?',
        (NATIVE_POSTING_KIND,'erp-expense-posting:'+allocation_id)).fetchone()
    from core.store import Store
    return Store.row(raw) if raw is not None else None


def accrual_binding(db,claim_id,alias=None):
    table=(alias+'.' if alias else '')+'records'
    raw=db.execute('SELECT * FROM '+table+' WHERE kind=? AND dedupe=?',
        (NATIVE_ACCRUAL_KIND,'erp-expense-accrual:'+claim_id)).fetchone()
    from core.store import Store
    return Store.row(raw) if raw is not None else None


def basis(row):
    data=row['data']
    return sha256(encoded({k:data.get(k) for k in ('facts','sources','approval','originals')}).encode()).hexdigest()


def audit_head(db,alias=None):
    table=(alias+'.' if alias else '')+'events'
    row=db.execute('SELECT seq,digest FROM '+table+' ORDER BY seq DESC LIMIT 1').fetchone()
    return list(row) if row else [0,None]


class ExpenseSourceReader:
    def __init__(self,finance):
        self.finance=finance

    def visible(self,row,actor):
        if not self.finance.reimbursements.office_policy.visible(row,actor):
            raise Missing('未找到当前账号可以查看的报销申请。')

    def choices(self,actor,q='',before=None,limit=50):
        if not set(actor['roles'])&{'ADMIN','OPERATOR','REVIEWER'}:
            raise Missing('请由财务或审批人员查看可入账报销。')
        policy=self.finance.reimbursements.office_policy
        # read_scope requires the live session; apply a tenant-bound SQL
        # prefilter and the same visible() decision to each returned row.
        sql="kind='reimbursement' AND json_extract(data,'$.office_schema')=1 AND json_extract(data,'$.office_owner.tenant_id')=? AND json_extract(data,'$.status') IN ('approved','closed')"
        args=[actor['tenant_id']]
        with self.finance.store.connect() as db:
            if before:
                cursor=db.execute('SELECT rowid FROM records WHERE id=? AND '+sql,[identifier(before),*args]).fetchone()
                if cursor is None:raise Conflict('来源查询位置已改变，请重新查询。')
                sql+=' AND rowid<?';args.append(cursor['rowid'])
            if q.strip():
                sql+=" AND instr(lower(json_extract(data,'$.facts.code')||' '||json_extract(data,'$.facts.title')||' '||json_extract(data,'$.facts.claimant')),lower(?))>0"
                args.append(q.strip())
            rows=[self.finance.store.row(x) for x in db.execute('SELECT * FROM records WHERE '+sql+' ORDER BY rowid DESC LIMIT ?',[*args,limit+1])]
            items=[]
            for row in rows[:limit]:
                if not policy.visible(row,actor):continue
                data=row['data'];facts=data['facts'];approved=data.get('approval') or {}
                binding=accrual_binding(db,row['id'])
                if binding is not None and not expense_binding_shape(binding,NATIVE_ACCRUAL_KIND):
                    binding=None
                items.append({'id':row['id'],'version':row['version'],'code':facts['code'],'title':facts['title'],
                    'claimant':facts['claimant'],'submitted_on':facts['submitted_on'],
                    'amounts':deepcopy(approved.get('amounts',[])),
                    'accounting_active':bool((binding or {}).get('data',{}).get('active'))})
            return {'items':items,'next':rows[limit-1]['id'] if len(rows)>limit else None}

    def load(self,kind,source_id,actor):
        if kind not in EXPENSE_DOCUMENTS:raise Conflict('报销入账类型不正确。')
        source_id=identifier(source_id);native=self.finance.reimbursements
        with self.finance.store.connect() as db:
            allocation=None
            if kind=='expense_settlement':
                allocation=self.finance.store.get(source_id,db)
                if allocation['kind']!='reimbursement_settlement' or allocation['data']['status']!='active':
                    raise Conflict('付款归属已解除或类型不符，请核对原报销记录。')
                claim=native.row(allocation['data']['claim_id'],db)
            else:claim=native.row(source_id,db)
            self.visible(claim,actor)
            if claim['data']['status'] not in {'approved','closed'} or not claim['data'].get('approval'):
                raise Conflict('请先由其他审批人批准报销申请，再登记费用入账。')
            native.office_policy.payment_ready(claim)
            check=native.detail(claim,db)
            if check['problems']:raise Conflict(check['problems'][0])
            if allocation and not any(x['id']==allocation['id'] for x in check['settlements'] if x['data']['status']=='active'):
                raise Conflict('本次资金归属不属于当前有效报销，请重新选择。')
            cash=self.finance.entry(allocation['data']['entry_id'],db) if allocation else None
            if cash:self.finance.source(cash,db)
            binding=posting_binding(db,allocation['id']) if allocation else None
            if binding is not None and not expense_binding_shape(binding,NATIVE_POSTING_KIND):binding=None
            bindings={x['id']:posting_binding(db,x['id']) for x in check['settlements'] if x['data']['status']=='active'}
            bindings={key:value for key,value in bindings.items() if value is not None and expense_binding_shape(value,NATIVE_POSTING_KIND)}
            return {'kind':kind,'claim':deepcopy(claim),'allocation':deepcopy(allocation),
                'cash':deepcopy(cash),'check':deepcopy(check),'basis':basis(claim),
                'binding':deepcopy(binding),'settlement_bindings':bindings,
                'accrual_binding':deepcopy(accrual_binding(db,claim['id'])),
                'finance_head':audit_head(db),'source_id':source_id}

    def check_external(self,snapshot):
        current=self.finance.reimbursements.sources(snapshot['claim']['data']['facts'])
        if current!=snapshot['check']['sources']:
            raise Conflict('报销票据来源已变化，请重新核对报销申请后入账。')


class ExpenseNative:
    def expense_finance(self):
        finance=getattr(self,'finance_service',None)
        if finance is None or finance.store.mode!=self.store.mode:
            raise Conflict('报销财务资料暂不可用，请核对当前业务工作区。')
        return finance,AttachedStore(self.db,finance.store)

    def expense_snapshot(self,kind,source_id):
        snapshot=getattr(self,'expense_source_snapshot',None)
        if not snapshot or snapshot['kind']!=kind or snapshot['source_id']!=identifier(source_id):
            raise Conflict('报销来源尚未完成核对，请重新打开表单。')
        _,finance=self.expense_finance()
        if not getattr(self,'_expense_snapshot_checked',False):
            if audit_head(self.db,finance.alias)!=snapshot['finance_head']:
                raise Conflict('报销或资金记录刚被更新，请刷新来源后重试。')
            for key in ('claim','allocation','cash'):
                previous=snapshot[key]
                if previous and finance.get(previous['id'])!=previous:
                    raise Conflict('来源记录已改变，请重新核对后办理。')
            self._expense_snapshot_checked=True
        return snapshot

    def expense_posting_binding(self,allocation_id):
        _,participant=self.expense_finance()
        return posting_binding(self.db,allocation_id,participant.alias)

    def expense_accrual_binding(self,claim_id):
        _,participant=self.expense_finance()
        return accrual_binding(self.db,claim_id,participant.alias)

    def bind_expense_accrual(self,claim,document,journal,reason):
        from uuid import uuid4
        from .repository import timestamp
        _,participant=self.expense_finance();prior=self.expense_accrual_binding(claim['id'])
        if prior:expense_binding_shape(prior,NATIVE_ACCRUAL_KIND,strict=True)
        values={'claim_id':claim['id'],'claim_version':claim['version'],'basis':basis(claim),
            'amount':document['data']['total'],'tenant_id':self.tenant,'active':True,
            'document_id':document['id'],'document_code':document['data']['code'],'journal_id':journal['id']}
        if prior:
            if prior['data']['tenant_id']!=self.tenant or prior['data']['active']:
                raise Conflict('本报销已有其他费用入账关联，请核对原记录。')
            return self.native_expense_event(participant,prior,{**prior['data'],**values},'erp.expense.accrue',reason,document)
        event={'action':'erp.expense.accrue','actor':self.username,'actor_identity':self.identity(),
            'at':timestamp(),'occurred_on':self.finance_service.today().isoformat(),'note':reason,
            'posting_date':document['data']['posting_date'],'erp_document_id':document['id'],
            'erp_document_code':document['data']['code']}
        return participant.insert(str(uuid4()),NATIVE_ACCRUAL_KIND,{**values,'history':[event]},
            dedupe='erp-expense-accrual:'+claim['id'])

    def bind_expense_settlement(self,allocation,document,journal,reason):
        from uuid import uuid4
        from .repository import timestamp
        _,participant=self.expense_finance();prior=self.expense_posting_binding(allocation['id'])
        if prior:expense_binding_shape(prior,NATIVE_POSTING_KIND,strict=True)
        values={'allocation_id':allocation['id'],'claim_id':allocation['data']['claim_id'],
            'tenant_id':self.tenant,'active':True,'document_id':document['id'],
            'document_code':document['data']['code'],'journal_id':journal['id']}
        if prior:
            if prior['data']['tenant_id']!=self.tenant or prior['data']['active']:
                raise Conflict('该资金归属已有其他入账关联，请核对原记录。')
            return self.native_expense_event(participant,prior,{**prior['data'],**values},'erp.expense.settlement',reason,document)
        event={'action':'erp.expense.settlement','actor':self.username,'actor_identity':self.identity(),
            'at':timestamp(),'occurred_on':self.finance_service.today().isoformat(),'note':reason,
            'posting_date':document['data']['posting_date'],'erp_document_id':document['id'],
            'erp_document_code':document['data']['code']}
        return participant.insert(str(uuid4()),NATIVE_POSTING_KIND,{**values,'history':[event]},
            dedupe='erp-expense-posting:'+allocation['id'])

    def native_expense_event(self,participant,row,values,action,reason,source):
        from .repository import timestamp
        data=deepcopy(values)
        if len(data.get('history',[]))>=2000:raise Conflict('原业务办理历史已达上限，请先核对归档安排。')
        event={'action':action,'actor':self.username,'actor_identity':self.identity(),
            'at':timestamp(),'occurred_on':self.finance_service.today().isoformat(),
            'posting_date':source['data']['posting_date'],'note':reason,
            'erp_document_id':source['id'],'erp_document_code':source['data']['code']}
        data.setdefault('history',[]).append(event)
        from finance_operations.expense_sources import MAX_RECORD_BYTES
        if len(encoded(data).encode())>MAX_RECORD_BYTES:raise Conflict('原业务历史超过保存容量，请先核对归档安排。')
        return participant.change(row,data,action)
