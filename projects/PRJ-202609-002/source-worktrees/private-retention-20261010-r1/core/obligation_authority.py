"""Account scope for native company obligations; private employee facts excluded.

The optional native write context is per-request. Legacy owner-mode calls keep
their established behavior; ERP accounting locks apply independently of context.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy

from core.erp_office_policy import actor_snapshot
from core.store import Conflict,Missing,Store

_GUARD=ContextVar('office_obligation_guard',default=None)
_SHARE=ContextVar('office_obligation_share_contract',default=False)
_REASON=ContextVar('office_obligation_reason',default=None)
STAFF={'ADMIN','OPERATOR','REVIEWER'}
SCOPE_KIND='erp_obligation_scope'
ACCRUAL_KIND='erp_service_accrual'
SETTLEMENT_KIND='erp_obligation_posting'
NONCASH_KIND='erp_obligation_noncash'


def scoped_sql():
    return ("kind='obligation' AND json_extract(data,'$.facts.employee_id') IS NULL AND json_extract(data,'$.facts.employee_category') IS NULL AND ("
        "(json_extract(data,'$.office_schema')=1 AND json_extract(data,'$.office_owner.tenant_id')=?) OR "
        "id IN (SELECT json_extract(scope.data,'$.obligation_id') FROM records scope WHERE scope.kind='erp_obligation_scope' AND json_extract(scope.data,'$.owner.tenant_id')=?))")


@contextmanager
def office_scope(guard,*,share_contract=False,reason=None):
    if not callable(guard):raise ValueError('office obligation needs a transaction guard')
    token=_GUARD.set(guard);share=_SHARE.set(share_contract);note=_REASON.set(reason)
    try:yield
    finally:_REASON.reset(note);_SHARE.reset(share);_GUARD.reset(token)


def guard():return _GUARD.get()


def identity():return _GUARD.get()() if _GUARD.get() else None


def signature():return {'share_contract_summary':_SHARE.get(),'reason':_REASON.get()} if _GUARD.get() else None


def scope_row(db,object_id):
    raw=db.execute('SELECT * FROM records WHERE kind=? AND dedupe=?',(SCOPE_KIND,'office-obligation:'+object_id)).fetchone()
    return Store.row(raw) if raw else None


def owner(row,db):
    d=row['data'];value=d.get('office_owner') if d.get('office_schema')==1 else None
    if not isinstance(value,dict) or not isinstance(value.get('actor'),str) or not value['actor'].startswith('platform:'):
        link=scope_row(db,row['id']);value=link['data'].get('owner') if link else None
    if not isinstance(value,dict) or not isinstance(value.get('actor'),str) or not value['actor'].startswith('platform:'):return None
    return value


def require(row,actor,db,*,action=None):
    who=owner(row,db)
    if row['kind']!='obligation' or row['data']['facts'].get('employee_id') or row['data']['facts'].get('employee_category') or not who or who.get('tenant_id')!=actor['tenant_id']:
        raise Missing('未找到当前工作区可办理的公司往来。')
    roles=set(actor['roles'])
    if not roles&STAFF:raise Missing('请由财务或审批人员办理公司往来。')
    if action in {'confirm','amend','cancel','reopen'} and (action in {'confirm','reopen'} or row['data']['status']!='draft'):
        if 'REVIEWER' not in roles:raise Conflict('请由审批人核对本次往来确认或更正。')
        if actor['username']==who['actor']:raise Conflict('不能审批本人经办的往来，请交由其他审批人。')
    elif action and not roles&{'ADMIN','OPERATOR'}:raise Conflict('请由财务经办人员保存本次办理。')
    if action in {'amend','cancel'} and row['data']['status']=='draft' and actor['username']!=who['actor'] and 'ADMIN' not in roles:
        raise Conflict('请由原往来经办人修改草稿。')
    return who


def action_rules(row,action,db):
    who=owner(row,db)
    review=action in {'confirm','reopen'} or action in {'amend','cancel'} and row['data']['status']!='draft'
    return {'roles':{'REVIEWER'} if review else {'ADMIN','OPERATOR'},'exclude_actor':who['actor'] if review else None,
        'admin':False,'draft_owner':who['actor'] if action in {'amend','cancel'} and row['data']['status']=='draft' else None}


def check_rules(rules,actor):
    if not set(actor['roles'])&rules['roles'] or rules['admin'] and 'ADMIN' not in actor['roles']:
        raise Conflict('本次办理所需权限已有变化，请重新登录后核对。')
    if rules['exclude_actor']==actor['username']:raise Conflict('不能审批本人经办的往来，请交由其他审批人。')
    if rules['draft_owner'] and rules['draft_owner']!=actor['username'] and 'ADMIN' not in actor['roles']:
        raise Conflict('当前账号无权修改其他经办人的往来草稿。')


def summary(value):
    return {k:deepcopy(value[k]) for k in ('kind','id','version','label','party','currency','total','fingerprint')}


def contract_grant(row,db):
    value=row['data'].get('office_contract_basis')
    if value is None:
        bound=scope_row(db,row['id']);value=bound['data'].get('contract_basis') if bound else None
    return deepcopy(value)


def permit_basis(native,row,actor,db,*,sharing=False):
    """Publish only a current summary; never let live legal edits widen a grant."""
    if row['data']['facts']['basis_kind']!='contract':return None
    current=native.basis(row['data']['facts'],db);saved=contract_grant(row,db)
    if saved and saved['fingerprint']==current['fingerprint']:return saved
    if 'ADMIN' not in actor['roles'] or not sharing:
        raise Conflict('合同约定已变化或尚未提供财务摘要，请由管理员核对并明确提供当前摘要。')
    return summary(current)


def created(values,db):
    actor=identity()
    if actor is None:return values
    if not set(actor['roles'])&{'ADMIN','OPERATOR'}:raise Conflict('请由财务经办人登记公司往来。')
    if values['facts'].get('employee_id') or values['facts'].get('employee_category'):raise Conflict('员工往来请在人事专属入口办理。')
    if values['facts']['basis_kind']=='contract' and ('ADMIN' not in actor['roles'] or not _SHARE.get()):
        raise Conflict('请由管理员核对原合同，并明确提供本往来所需的合同摘要。')
    return {**values,'office_schema':1,'office_owner':actor_snapshot(actor),
        'office_creation_reason':_REASON.get(),
        'office_contract_basis':summary(values['basis']) if values['facts']['basis_kind']=='contract' else None}


def before(native,row,action,body,db):
    actor=identity()
    if actor is None:return
    require(row,actor,db,action=action)
    # Amend can replace the selected basis. ADMIN must explicitly share it;
    # ordinary staff cannot replace a granted contract with a private one.
    if action=='amend':
        future=body.facts.model_dump(mode='json')
        if future.get('employee_id'):raise Conflict('公司往来不能改为员工私密事项。')
        if future['basis_kind']=='contract' and future['basis_id']!=row['data']['facts']['basis_id']:
            if 'ADMIN' not in actor['roles'] or not _SHARE.get():raise Conflict('更换合同来源须由管理员核对并明确提供摘要。')
        permit_basis(native,{**row,'data':{**row['data'],'facts':future}},actor,db,sharing=_SHARE.get())
    elif action=='confirm':permit_basis(native,row,actor,db,sharing=_SHARE.get())


def active_accrual(db,object_id):
    return db.execute("SELECT 1 FROM records WHERE kind=? AND json_extract(data,'$.obligation_id')=? AND json_extract(data,'$.active')=1 LIMIT 1",(ACCRUAL_KIND,object_id)).fetchone() is not None


def active_settlement(db,allocation_id):
    return db.execute("SELECT 1 FROM records WHERE kind=? AND json_extract(data,'$.allocation_id')=? AND json_extract(data,'$.active')=1 LIMIT 1",(SETTLEMENT_KIND,allocation_id)).fetchone() is not None


def assert_mutable(row,action,db,allocation_id=None):
    if action in {'amend','cancel'} and db.execute("SELECT 1 FROM records WHERE kind='erp_employee_advance_receivable' AND json_extract(data,'$.obligation_id')=? AND json_extract(data,'$.active')=1 LIMIT 1",(row['id'],)).fetchone():
        raise Conflict('本员工应收关联已入账发放，请先核对资金与凭证更正，再修改或取消原借款；原历史保留。')
    if action in {'amend','cancel'} and db.execute("SELECT 1 FROM records WHERE kind=? AND json_extract(data,'$.obligation_id')=? AND json_extract(data,'$.active')=1 LIMIT 1",(NONCASH_KIND,row['id'])).fetchone():
        raise Conflict('本往来仍有已入账非现金差额，请先冲销相关差额，再更正原约定。')
    if action in {'amend','cancel'} and db.execute("SELECT 1 FROM records WHERE kind=? AND json_extract(data,'$.obligation_id')=? AND json_extract(data,'$.active')=1 LIMIT 1",(SETTLEMENT_KIND,row['id'])).fetchone():
        raise Conflict('本往来仍有已入账资金，请先更正相关资金凭证，再调整原约定。')
    if action in {'amend','cancel'} and active_accrual(db,row['id']):
        raise Conflict('本往来已有履约凭证，请先处理相关资金并冲销履约入账，再更正原约定。')
    if action=='release' and active_settlement(db,str(allocation_id)):
        raise Conflict('本资金归属已有记账凭证，请先冲销该资金凭证，再解除原归属。')


def event(values):
    actor=identity()
    return {**values,'actor_identity':actor_snapshot(actor)} if actor else values


def after(native,row,data,action,db):
    actor=identity()
    if actor and action in {'confirm','amend'}:
        candidate={**row,'data':data}
        provided=permit_basis(native,candidate,actor,db,sharing=_SHARE.get())
        if provided is not None:data['office_contract_basis']=provided
    return data
