"""Company-scoped payroll source snapshots and request-local native hooks.

Legacy batches require explicit ADMIN adoption. No names/amounts infer company.
Original snapshots/cycles/history remain stored; public payroll views project
ordinary employee/time facts without exposing unrelated HR case details.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from functools import wraps

from core import people_authority as people_scope
from core.store import Conflict,Missing,Store

SCOPE='erp_payroll_scope'
_CONTEXT=ContextVar('office_payroll_scope',default=None)
_SOURCE=ContextVar('payroll_source_company',default=None)
_SOURCE_SCHEMA=ContextVar('payroll_source_schema',default=None)
EMPLOYEE_FIELDS=('code','name','role','department','location','start','end','status','probation_end','confirmed_on')
TIME_FIELDS=('code','employee_id','category','starts_on','ends_on','quantity','unit','status','actual_quantity','office_tenant_id')


@contextmanager
def office_scope(guard,*,tenant=None,before=None,after=None):
    if not callable(guard):raise ValueError('office payroll needs a transaction guard')
    token=_CONTEXT.set({'guard':guard,'tenant':tenant,'before':before,'after':after})
    try:
        with source_scope(tenant,'company/1'):yield
    finally:_CONTEXT.reset(token)


@contextmanager
def source_scope(tenant,schema=None):
    outer=_SOURCE.get()
    if tenant is not None and outer is not None and tenant!=outer:
        raise Missing('工资批次和人员来源的公司归属不一致，请重新核对。')
    token=_SOURCE.set(tenant if tenant is not None else outer)
    schema_token=_SOURCE_SCHEMA.set(schema)
    try:yield
    finally:
        _SOURCE_SCHEMA.reset(schema_token)
        _SOURCE.reset(token)


def current_tenant():return _SOURCE.get()
def projected():return _SOURCE_SCHEMA.get()=='company/1'
def guard():
    value=_CONTEXT.get();return value['guard'] if value else None
def before(action,row,db,data=None):
    value=_CONTEXT.get()
    return value['before'](action,row,db,data) if value and value['before'] else data
def after(action,row,data,db):
    value=_CONTEXT.get()
    return value['after'](action,row,data,db) if value and value['after'] else data


def company(row,db):
    tenant=row['data'].get('office_tenant_id')
    raw=db.execute('SELECT * FROM records WHERE kind=? AND dedupe=?',(SCOPE,'office-payroll:'+row['id'])).fetchone()
    if raw:
        linked=Store.row(raw)
        if linked['data'].get('batch_id')!=row['id'] or tenant is not None and tenant!=linked['data'].get('tenant_id'):
            raise Conflict('工资批次公司归属不一致，请核对原认领记录。')
        tenant=linked['data'].get('tenant_id')
    return tenant


def scoped_batch(callback):
    @wraps(callback)
    def scoped(self,row,db,*args,**kwargs):
        with source_scope(company(row,db),row['data'].get('office_payroll_source')):
            return callback(self,row,db,*args,**kwargs)
    return scoped


def public(value):
    """Projection only, never rewrite or rehash a retained native snapshot."""
    if isinstance(value,list):return [public(x) for x in value]
    if not isinstance(value,dict):return deepcopy(value)
    if value.get('kind') in {'employee','time_request'} and isinstance(value.get('data'),dict):
        names=EMPLOYEE_FIELDS if value['kind']=='employee' else TIME_FIELDS
        return {'id':value['id'],'kind':value['kind'],'version':value['version'],
            'data':{k:deepcopy(value['data'].get(k)) for k in names}}
    if set(value)>={'record','policy_check','usable','crosses_period'} and isinstance(value.get('record'),dict) and value['record'].get('kind')=='time_request':
        check=value.get('policy_check')
        return {'record':public(value['record']),'usable':value['usable'],'crosses_period':value['crosses_period'],
            'policy_check':{'needs_recheck':bool(check.get('needs_recheck'))} if isinstance(check,dict) else None}
    return {k:public(v) for k,v in value.items()}


def time_record(store,object_id,tenant,db):
    row=store.get(object_id,db)
    if row['kind']!='time_request' or row['data'].get('office_tenant_id') not in {None,tenant}:
        raise Missing('工资参考事项不属于本公司，请核对原批次来源。')
    people_scope.employee(store,row['data']['employee_id'],tenant,db)
    for link in row['data'].get('policy_links',[]):
        policy=store.get(link['policy_id'],db)
        if policy['kind']!='hr_policy' or policy['data'].get('office_tenant_id') not in {None,tenant}:
            raise Conflict('工资参考的人事制度不属于本公司，请先核对原事项的制度关联。')
    return row


def retained_scope(store,row,tenant,db):
    """Check every retained current/previous/cycle reference before disclosure.

    Do not silently remove foreign or unassigned historical recipients. Adoption
    must first resolve their real source records; old snapshots stay unchanged.
    """
    employees,times,attendances=set(),set(),set()
    budget=[0]
    def walk(value):
        budget[0]+=1
        if budget[0]>300000:raise Conflict('工资历史资料较多，请先安排完整归档核对。')
        if isinstance(value,list):
            for x in value:walk(x)
        elif isinstance(value,dict):
            if value.get('kind') in {'employee','time_request'} and isinstance(value.get('data'),dict):
                if value['data'].get('office_tenant_id') not in {None,tenant}:
                    raise Conflict('历史人员或事项记录属于其他公司，不能认领为本公司工资。')
                (employees if value['kind']=='employee' else times).add(value['id'])
                if value['kind']=='time_request':
                    employees.add(value['data']['employee_id'])
                # The nested HR object's own material/asset/task identifiers are
                # not payroll recipient/time-item references. Current typed
                # owner/company checks below remain mandatory.
                return
            for key,item in value.items():
                if key=='policy_check':continue
                if key=='employee_id' and isinstance(item,str):employees.add(item)
                if key=='item_id' and isinstance(item,str):times.add(item)
                if key=='attendance_id' and isinstance(item,str):attendances.add(item)
                if key in {'attendance_inputs','previous_attendance_inputs'} and isinstance(item,dict):attendances.update(item)
                if key in {'employees','previous_employees','statements','previous_statements'} and isinstance(item,dict):employees.update(item)
                if key in {'time_items','previous_time_items'} and isinstance(item,dict):times.update(item)
                walk(item)
    walk(row['data'])
    if len(employees)>4000 or len(times)>20000:raise Conflict('本批历次人员或事项较多，请先核对归档安排。')
    for object_id in employees:people_scope.employee(store,object_id,tenant,db)
    for object_id in times:time_record(store,object_id,tenant,db)
    if len(attendances)>40000:raise Conflict('本批历次日考勤较多，请先核对归档安排。')
    for object_id in attendances:
        meta=db.execute("SELECT kind,json_extract(data,'$.tenant_id') AS tenant,json_extract(data,'$.employee_id') AS employee FROM records WHERE id=?",(object_id,)).fetchone()
        if not meta or meta['kind']!='erp_people_attendance_day' or meta['tenant']!=tenant:raise Missing('工资历史日考勤不属于当前公司，请保留原批次并核对归属。')
        people_scope.employee(store,meta['employee'],tenant,db)
    return {'employees':sorted(employees),'time_items':sorted(times),'attendance_items':sorted(attendances)}
