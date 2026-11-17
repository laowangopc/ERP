"""Retained per-employee salary publication sources, not payment instructions."""
from copy import deepcopy
from hashlib import sha256
from core import people_authority as access
from core.erp_business.payroll_sources import native_values
from core.store import Conflict,Missing,encoded

KIND='erp_salary_slip'
REPORT='erp_salary_slip_report'
ACTIVE=('pending','published','void_pending')
STATES={'draft':'待核对','pending':'待发布审批','returned':'已退回','published':'已发布','void_pending':'作废待审批','voided':'已作废','cancelled':'已取消'}


def digest(value):return sha256(encoded(value).encode()).hexdigest()


def guard_batch(row,db):
    if db.execute("SELECT 1 FROM records WHERE kind=? AND json_extract(data,'$.batch_id')=? AND json_extract(data,'$.status') IN ('pending','published','void_pending') LIMIT 1",(KIND,row['id'])).fetchone():
        raise Conflict('本批已有待发布或已发布工资条，请先撤回发布审批或核准作废；原工资条和历史继续保留。')


def source(office,batch_id,version,employee_id,identity,db):
    office.batch(batch_id,identity,db)
    values,row,originals=native_values(office.native,batch_id,version,db,tenant=identity['tenant_id'])
    d=row['data'];item=d['employees'].get(employee_id)
    if not item or not item['included']:raise Conflict('该员工尚未纳入本批已归档工资，请先核对原批次。')
    person=access.employee(office.store,employee_id,identity['tenant_id'],db)
    for stage in ('prepared','reconciled','archived'):
        event=d['cycles'][-1].get(stage) or {};actor=event.get('actor_identity') or {}
        if actor.get('tenant_id')!=identity['tenant_id'] or actor.get('username')!=event.get('actor') or not str(actor.get('username','')).startswith('platform:') or not set(actor.get('roles',[]))&{'ADMIN','OPERATOR'}:
            raise Conflict('原工资准备和结算核对尚未对应统一账号，请先保留原轮次并重新核对。')
    amount=office.native.input_totals({employee_id:item})
    pinned=next((x for x in d['sources']['employees'] if x['id']==employee_id),None)
    if pinned is None:raise Conflict('原名单与本人工资来源不一致，请重新核对。')
    origin=item.get('compensation');statement=d['statements'][employee_id]
    snapshot={'employee':{'id':employee_id,'code':pinned['data']['code'],'name':pinned['data']['name'],'department':pinned['data'].get('department'),
        'role':pinned['data'].get('role')},'period':d['period'],'cutoff_on':d['cutoff_on'],'currency':'CNY','batch_code':d['code'],'cycle':values['cycle'],
        'lines':[{k:deepcopy(line[k]) for k in ('label','category','amount')} for line in item['lines']],
        'totals':{k:amount[k] for k in ('gross','deductions','net')},
        'employer':origin['totals']['employer'] if origin else None,'individual_tax':origin['withholding'] if origin else None,
        'calculation':{'id':origin['calculation_id'],'approved_version':origin['approved_version']} if origin else None,
        'payment_note':'工资条记录核对后的收入、扣款与净额；实际到账请核对银行记录或联系薪资经办。'}
    reference={'batch_id':row['id'],'batch_version':row['version'],'batch_basis':values['source_basis'],'cycle':values['cycle'],
        'source_fingerprint':d['sources']['fingerprint'],'employee_id':employee_id,'input_sha256':digest(item),
        'statement_sha256':digest(statement),'originals':[{'id':x['original_id'],'sha256':x['original']['sha256']} for x in item['lines']],
        'statement_original':{'id':statement['original_id'],'sha256':statement['original']['sha256']},'compensation':deepcopy(origin)}
    # Financial aggregate approval excludes every recipient's accounts. This
    # is a single-person publication: exclude actual preparers and this person's
    # current/historical accounts, without treating all other recipients as
    # authors of this employee's salary slip.
    actual={x.get('actor') for x in d['history'] if isinstance(x,dict)}
    actual.update(d.get('office_fact_editors',[]));actual.update(x['data'].get('actor') for x in originals)
    contributors=sorted({x for x in actual if isinstance(x,str)}|access.subject_actors(db,person['id']))
    value={'snapshot':snapshot,'reference':reference,'contributors':contributors}
    return {**value,'sha256':digest(value)}


def publication(row):
    d=row['data'];p=d.get('published')
    if not p:return None
    expected={'slip_id':row['id'],'tenant_id':d['tenant_id'],'employee_id':d['employee_id'],'period':d['period'],'replaces_id':d['replaces_id'],
        'code':d['code'],'source':d['source'],'employee_explanation':d['employee_explanation']}
    if any(p.get(k)!=v for k,v in expected.items()) or p.get('sha256')!=digest({k:v for k,v in p.items() if k!='sha256'}):
        raise Conflict('工资条发布内容与原核准快照不一致，请保留原记录并联系薪资经办。')
    return p


def ancestors(office,row,db):
    result=set();parent=row['data']['replaces_id'];d=row['data']
    while parent:
        if parent in result or len(result)>=100:raise Conflict('工资条更正关系待完整核对，请先安排归档。')
        meta=db.execute("SELECT kind,json_extract(data,'$.tenant_id') AS tenant_id,json_extract(data,'$.employee_id') AS employee_id,json_extract(data,'$.period') AS period FROM records WHERE id=?",(parent,)).fetchone()
        if not meta or meta['kind']!=KIND or any(meta[k]!=d[k] for k in ('tenant_id','employee_id','period')):
            raise Missing('原工资条与当前公司、员工或工资月份不一致。')
        prior=office.store.get(parent,db);p=prior['data']
        if prior['kind']!=KIND or any(p.get(k)!=d[k] for k in ('tenant_id','employee_id','period')) or not publication(prior):
            raise Missing('原工资条与当前公司、员工或工资月份不一致。')
        result.add(parent);parent=p['replaces_id']
    return result
