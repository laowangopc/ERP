"""Native HR account scope and retained employee/account links.

No name-based identity matching. Legacy employees require explicit company
adoption; an account link does not mutate employee facts or unlock private
materials. Request-local callbacks add authority to existing native commands.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from datetime import datetime,timezone
from hashlib import sha256
from uuid import uuid4

from core.store import Conflict,Missing,Store,encoded

SCOPE='erp_employee_scope'
BINDING='erp_employee_account'
_CONTEXT=ContextVar('office_people_context',default=None)


def row(db,kind,dedupe):
    value=db.execute('SELECT * FROM records WHERE kind=? AND dedupe=?',(kind,dedupe)).fetchone()
    return Store.row(value) if value else None


def scope(employee,db):
    d=employee['data'];tenant=d.get('office_tenant_id');linked=row(db,SCOPE,'office-employee:'+employee['id'])
    if linked:
        if tenant is not None and tenant!=linked['data']['tenant_id']:raise Conflict('员工档案公司归属不一致，请由管理员核对原分配。')
        tenant=linked['data']['tenant_id']
    return tenant


def employee(store,employee_id,tenant,db):
    value=store.get(employee_id,db)
    if value['kind']!='employee' or scope(value,db)!=tenant:raise Missing('未找到本公司的员工档案，请联系管理员核对档案分配。')
    return value


def binding(db,employee_id):return row(db,BINDING,'office-employee-account:'+employee_id)


def mine(db,identity):
    values=db.execute('SELECT * FROM records WHERE kind=? AND json_extract(data,\'$.tenant_id\')=? AND json_extract(data,\'$.actor\')=? AND json_extract(data,\'$.active\')=1 LIMIT 2',
        (BINDING,identity['tenant_id'],identity['username'])).fetchall()
    if len(values)>1:raise Conflict('本账号关联了多位员工，请由管理员核对；原记录继续保留。')
    return Store.row(values[0]) if values else None


def subject_actors(db,employee_id):
    value=binding(db,employee_id)
    if not value:return set()
    d=value['data'];actors={d['actor']}
    for event in d['history']:
        actors.update(x for x in (event.get('previous_actor'),event.get('subject_actor')) if x)
    return actors


def public_employee(value):
    return {'id':value['id'],'version':value['version'],'data':{k:deepcopy(value['data'].get(k)) for k in
        ('code','name','role','department','location','start','probation_end','status','end','confirmed_on')}}


@contextmanager
def office_scope(guard,before,after):
    if not all(callable(x) for x in (guard,before,after)):raise ValueError('HR scope requires explicit guarded callbacks')
    token=_CONTEXT.set({'guard':guard,'before':before,'after':after})
    try:yield
    finally:_CONTEXT.reset(token)


def guard():
    value=_CONTEXT.get();return value['guard'] if value else None


def before(action,value,db,data=None):
    context=_CONTEXT.get()
    return context['before'](action,value,db,data) if context else data


def after(action,value,data,db):
    context=_CONTEXT.get()
    return context['after'](action,value,data,db) if context else data


def create_employee(store,data,key,code):
    """Preserve legacy creation when outside the account-bound adapter."""
    if not guard():return store.create('employee',data,key,dedupe=code)
    def operation(db):
        values=before('employee-create',None,db,deepcopy(data))
        if db.execute('SELECT 1 FROM records WHERE dedupe=?',(code,)).fetchone():raise Conflict('员工编号已存在，请从名册打开原档案。')
        object_id=str(uuid4());db.execute('INSERT INTO records VALUES(?,?,?,?,?)',(object_id,'employee',1,encoded(values),code));store.event(db,object_id,'created',1)
        return store.get(object_id,db)
    return store.command(key,['office.employee-create',data,code],operation,guard=guard())


def wrap_change(change,action):
    def wrapped(value,db):
        before(action,value,db)
        return after(action,value,change(value,db),db)
    return wrapped


def employee_change(store,object_id,version,action,key,payload,change):
    """Retain the native command and add request-local employee authority."""
    return store.change(object_id,version,action,key,payload,
        wrap_change(change,action) if guard() else change,guard=guard())


def approved_plan_effect(row,data,db):
    """Audit native due-plan rechecks; never approve or alter their decisions."""
    tenant=scope(row,db)
    if tenant is None:return data
    result=deepcopy(data);history=result.setdefault('office_employment_history',[])
    if len(history)>=2000:raise Conflict('员工计划核对记录较多，请先安排完整归档。')
    keys=('role','department','location','status','start','probation_end','probation_status','end','confirmed_on','tasks')
    old={x['id']:x for x in row['data'].get('employment_history',[])}
    history.append({'id':str(uuid4()),'at':datetime.now(timezone.utc).isoformat(),'action':'plan_effect','native_action':'employment.effective',
        'actor':{'actor':'system:approved-employment-plan','display_name':'已核准计划到期核对','tenant_id':tenant,'roles':[]},
        'note':'按原核准计划核对日期、任职资料及原件；生效或待重新核对的结果保留在原决定中。',
        'changes':{k:{'before':deepcopy(row['data'].get(k)),'after':deepcopy(result.get(k))} for k in keys if row['data'].get(k)!=result.get(k)},
        'previous_events':[deepcopy(old[x['id']]) for x in result.get('employment_history',[]) if x['id'] in old and x!=old[x['id']]],'source_version':row['version']})
    return result
