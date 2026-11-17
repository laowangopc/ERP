"""Explicit, retained adoption of approved salary calculations by native payroll.

Helpers share the caller's people transaction. No payroll batch is fabricated,
no separate writer is opened and no approved calculation is treated as payment.
"""
import base64
import json
from copy import deepcopy
from decimal import Decimal
from hashlib import sha256
from uuid import UUID

from fastapi import Depends,Request
from pydantic import ValidationError
from core import payroll_scope as scope
from core.compensation_sources import PREFIX,digest,month
from core.erp_business.api import BusinessCommand
from core.erp_business.repository import fields,identifier,timestamp
from core.store import Conflict,Missing
from core.workflow_files import validate_file,MAX_CASE_BYTES
from core.write_authority import protected_write


def duplicate_batches(native,row,employee_id,db):
    """Read only IDs/company metadata before deciding whether a peer is visible."""
    tenant=scope.company(row,db);result=[]
    candidates=db.execute("SELECT id,json_extract(data,'$.office_tenant_id') AS tenant FROM records WHERE kind=? AND id<>? AND json_extract(data,'$.period')=? AND json_extract(data,'$.status')<>'cancelled' AND EXISTS (SELECT 1 FROM json_each(data,'$.employees') WHERE key=? AND json_extract(value,'$.included')=1 AND json_type(value,'$.compensation')='object') ORDER BY id LIMIT 1001",
        (native.kind,row['id'],row['data']['period'],employee_id)).fetchall()
    if len(candidates)>1000:raise Conflict('同月工资批次较多，请先安排完整核对。')
    for item in candidates:
        peer=scope.company({'id':item['id'],'data':{'office_tenant_id':item['tenant']}},db)
        if peer is None or tenant is None or peer==tenant:
            result.append({'id':item['id'] if tenant is not None and peer==tenant else None,'unassigned':peer is None})
    return result


def require_unique(native,row,employee_id,db):
    if duplicate_batches(native,row,employee_id,db):
        raise Conflict('该员工本月已有其他批次采用工资，或旧批次公司归属待核对。请先在原批次解除采用或取消，再办理本批；原历史继续保留。')


def selected_source(native,row,employee_id,calculation_id,db,*,new_use=True):
    tenant=scope.company(row,db)
    service=getattr(native.service,'office_compensation',None)
    if tenant is None or service is None:raise Conflict('请先核对本批公司归属及薪资方案入口。')
    # Internal source verification, not a public read or an impersonated actor.
    identity={'tenant_id':tenant}
    calculation=service.get(identifier(calculation_id),'calculation',identity,db)
    approved=service.approved(calculation);f=approved['fields']
    if f['employee_id']!=employee_id or f['period']!=row['data']['period']:
        raise Conflict('核准测算与本批员工或工资月份不一致。')
    if row['data']['cutoff_on']!=month(f['period'])[1].isoformat():
        raise Conflict('采用整月测算时，人员资料截止日期须为该工资月最后一天。')
    peers=[native.store.row(x) for x in db.execute("SELECT * FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.fields.employee_id')=? AND json_extract(data,'$.fields.period')=? AND json_type(data,'$.approved')='object' ORDER BY id LIMIT 101",
        (PREFIX+'calculation',tenant,employee_id,f['period']))]
    if len(peers)>100:raise Conflict('本月工资核准版本较多，请先安排完整归档。')
    shadowed=set()
    for peer in peers:shadowed|=service.ancestors(peer,identity,db)
    active=[x['id'] for x in peers if x['id'] not in shadowed and x['data']['status']=='approved']
    if active!=[calculation['id']]:raise Conflict('请采用本员工本月唯一当前生效的核准测算；更正或停用后不会自动恢复旧版本。')
    check=service.ready(calculation,identity,db)
    if check['needs_recheck'] or check['error'] or approved['calculated']['provisional']:
        raise Conflict('原核准测算、绩效或税务依据待重新核对，不能直接作为本批工资。')
    if new_use:
        from core.compensation_receipt_basis import require_current
        require_current(service,calculation,identity,db)
    return calculation,approved


def grouped_lines(approved):
    groups={}
    for line in approved['calculated']['lines']:
        if line['category']=='employer':continue
        key=(line['category'],line['component_code'],line['name'],line['tax_treatment'])
        groups[key]=groups.get(key,Decimal('0'))+Decimal(line['amount'])
    result=[{'label':name,'category':category,'amount':format(amount,'.2f'),'component_code':code,'tax_treatment':treatment}
        for (category,code,name,treatment),amount in groups.items()]
    if not result or len(result)>40:raise Conflict('本月工资项目超过原批次单人容量，请先核对分段结构，不能截断明细。')
    return result


def source_document(approved):
    return ('核准工资测算采用依据\n'+json.dumps({'schema':'approved-salary-adoption/1','approved':approved},ensure_ascii=False,indent=2)).encode('utf-8')


def origin_problem(native,row,employee_id,item,db):
    origin=item.get('compensation')
    if origin is None:return None
    try:
        if origin['schema']!='approved-compensation-input/1' or not item['included']:raise ValueError()
        calculation,approved=selected_source(native,row,employee_id,origin['calculation_id'],db,new_use=False)
        if any(origin[k]!=v for k,v in {'approved_version':approved['version'],'approved_sha256':approved['sha256'],
            'source_sha256':approved['source_sha256'],'totals':approved['calculated']['totals'],
            'withholding':approved['calculated']['withholding']['current_withholding']}.items()):raise ValueError()
        meta,raw=native.files.read(row['id'],origin['original_id'],db)
        if sha256(raw).hexdigest()!=origin['original_sha256'] or raw!=source_document(approved):raise ValueError()
        expected=[{**x,'original_id':meta['id'],'original':meta,'reference':approved['fields']['code']+' · 核准第 '+str(approved['version'])+' 版'} for x in grouped_lines(approved)]
        if item['lines']!=expected or digest(item['lines'])!=origin['input_sha256']:raise ValueError()
        if digest({'schema':'approved-salary-adoption/1','approved':approved})!=origin['snapshot_sha256']:raise ValueError()
        return None
    except (Conflict,Missing,ValueError,KeyError,TypeError,ArithmeticError):
        return '采用的核准测算、分段金额或原件已不一致，请先保留原轮次，重新打开并解除采用后再核对。'


def assert_dependents(service,changed,db):
    """A newly approved source may not silently invalidate retained batch inputs."""
    native=service.p.people.payroll;f=changed['data'].get('fields',{});kind=changed['kind'].removeprefix(PREFIX)
    if kind not in {'calculation','assignment','tax_rule','erp_people_performance_case'}:return
    tenant=changed['data']['tenant_id'];where='';args=[native.kind,tenant,scope.SCOPE,tenant]
    if kind=='calculation':
        ids={changed['id']}|service.ancestors(changed,{'tenant_id':tenant},db)
        where=' AND json_extract(i.value,\'$.compensation.calculation_id\') IN ('+','.join('?' for _ in ids)+')';args.extend(sorted(ids))
    elif kind=='assignment':
        where=" AND i.key=? AND json_extract(b.data,'$.period') BETWEEN ? AND ?";args.extend((f['employee_id'],f['starts_on'][:7],f['ends_on'][:7]))
    elif kind=='tax_rule':
        where=" AND json_extract(b.data,'$.period') BETWEEN ? AND ?";args.extend((f['starts_on'][:7],f['ends_on'][:7]))
    elif kind=='erp_people_performance_case':
        where=" AND i.key=? AND EXISTS (SELECT 1 FROM records c JOIN json_each(c.data,'$.calculated.basis.segments') s WHERE c.id=json_extract(i.value,'$.compensation.calculation_id') AND c.kind=? AND json_extract(c.data,'$.tenant_id')=? AND json_extract(s.value,'$.performance.performance_id')=?)"
        args.extend((changed['data']['employee_id'],PREFIX+'calculation',tenant,changed['id']))
    rows=db.execute("SELECT DISTINCT b.id FROM records b JOIN json_each(b.data,'$.employees') i WHERE b.kind=? AND (json_extract(b.data,'$.office_tenant_id')=? OR b.id IN (SELECT json_extract(data,'$.batch_id') FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=?)) AND json_extract(b.data,'$.status')<>'cancelled' AND json_extract(i.value,'$.included')=1 AND json_type(i.value,'$.compensation')='object'"+where+' LIMIT 501',args).fetchall()
    if len(rows)>500:raise Conflict('受影响工资批次较多，请先安排分期核对，不直接变更已采用依据。')
    for ref in rows:
        row=native.get(ref['id'],db)
        if scope.company(row,db)!=tenant:raise Conflict('原工资批次公司归属待核对。')
        for employee_id,item in row['data']['employees'].items():
            if item['included'] and origin_problem(native,row,employee_id,item,db):
                raise Conflict('本次变更影响已采用的工资批次 '+row['data']['code']+'。请先在原批次解除采用并保留更正轮次；财务汇总或凭证须按原流程撤销、冲销。')


class PayrollCompensation:
    def __init__(self,office):
        self.o=office;router=office.router;auth=office.auth

        @router.get('/native/{batch_id}/compensation-options')
        def options(batch_id:UUID,employee_id:UUID,request:Request,identity=Depends(auth.read)):
            office.require(identity,write=True)
            with office.store.readonly() as db:
                row=office.batch(str(batch_id),identity,db)
                with scope.source_scope(identity['tenant_id'],row['data'].get('office_payroll_source')):
                    sources=office.native.sources(row['data']['period'],row['data']['cutoff_on'],db)
                if str(employee_id) not in {x['id'] for x in sources['employees']}:raise Missing('员工不在本批当前来源中。')
                refs=db.execute("SELECT id FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.fields.employee_id')=? AND json_extract(data,'$.fields.period')=? AND json_extract(data,'$.status')='approved' LIMIT 101",
                    (PREFIX+'calculation',identity['tenant_id'],str(employee_id),row['data']['period'])).fetchall()
                if len(refs)>100:raise Conflict('本月核准版本较多，请先安排完整归档。')
                items=[]
                for ref in refs:
                    try:
                        calculation,approved=selected_source(office.native,row,str(employee_id),ref['id'],db)
                        require_unique(office.native,row,str(employee_id),db)
                        items.append({'id':calculation['id'],'code':approved['fields']['code'],'name':approved['fields']['name'],'approved_version':approved['version'],
                            'approved_sha256':approved['sha256'],'totals':approved['calculated']['totals']})
                    except (Conflict,Missing):pass
            office.read_guard(request,identity);office.require(identity,write=True)
            with office.store.readonly() as db:office.batch(str(batch_id),identity,db)
            return {'items':items,'source_fingerprint':sources['fingerprint'],'batch_version':row['version']}

        @router.post('/native/{batch_id}/employees/{employee_id}/compensation/{action}')
        def adopt(batch_id:UUID,employee_id:UUID,action:str,body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            if action not in {'adopt','detach'}:raise Missing('请选择采用核准测算或解除采用。')
            return self.change(str(batch_id),str(employee_id),action,body,request,identity)

    def change(self,batch_id,employee_id,action,body,request,identity):
        o=self.o;o.require(identity,write=True)
        allowed=('calculation_id','approved_version','approved_sha256','source_fingerprint') if action=='adopt' else ('source_fingerprint',)
        value=fields(body.fields,allowed,allowed)
        def update(row,db):
            data=o.native.editable(row,'draft');o.batch(batch_id,identity,db)
            from people_domain.payroll import SourceCommand
            source_body=SourceCommand(key=body.key,version=body.version,note=body.reason,confirmed=True,source_fingerprint=value['source_fingerprint'])
            sources=o.native.checked_sources(data,source_body,db)
            if employee_id not in {x['id'] for x in sources['employees']}:raise Missing('员工不在本批当前来源中。')
            previous=deepcopy(data['employees'].get(employee_id))
            if action=='detach':
                if not previous or not previous.get('compensation'):raise Conflict('当前员工没有采用核准测算，请重新打开。')
                item={'included':False,'note':body.reason,'actor':identity['username'],'source_fingerprint':sources['fingerprint'],'lines':[]}
            else:
                if previous and previous.get('included'):raise Conflict('请先解除原测算采用，或明确保存本轮不纳入，保留原金额后再采用新测算。')
                require_unique(o.native,row,employee_id,db)
                calculation,approved=selected_source(o.native,row,employee_id,identifier(value['calculation_id']),db)
                if type(value['approved_version']) is not int or approved['version']!=value['approved_version'] or approved['sha256']!=value['approved_sha256']:
                    raise Conflict('核准测算已变化，请重新打开并选择当前版本。')
                payload={'schema':'approved-salary-adoption/1','approved':approved}
                raw=source_document(approved)
                meta=validate_file('核准工资测算-'+approved['fields']['code']+'.txt',raw)
                originals=db.execute("SELECT json_extract(data,'$.size') AS size FROM records WHERE kind=? AND json_extract(data,'$.owner_id')=?",(o.native.files.kind,batch_id)).fetchall()
                if len(originals)>=160 or sum(x['size'] for x in originals)+len(raw)>MAX_CASE_BYTES:raise Conflict('本批原件已达容量，请先安排完整归档。')
                original=o.native._insert(db,o.native.files.kind,{**meta,'owner_id':batch_id,'content_base64':base64.b64encode(raw).decode('ascii'),
                    'actor':identity['username'],'at':timestamp(),'reason':body.reason})
                metadata=o.native.files.read(batch_id,original['id'],db)[0]
                lines=[{**x,'original_id':original['id'],'original':metadata,'reference':approved['fields']['code']+' · 核准第 '+str(approved['version'])+' 版'} for x in grouped_lines(approved)]
                origin={'schema':'approved-compensation-input/1','calculation_id':calculation['id'],'approved_version':approved['version'],'approved_sha256':approved['sha256'],
                    'source_sha256':approved['source_sha256'],'totals':deepcopy(approved['calculated']['totals']),
                    'withholding':approved['calculated']['withholding']['current_withholding'],'original_id':original['id'],'original_sha256':meta['sha256'],
                    'snapshot_sha256':digest(payload),'input_sha256':digest(lines)}
                data['originals'].append(original['id'])
                item={'included':True,'note':body.reason,'actor':identity['username'],'source_fingerprint':sources['fingerprint'],'lines':lines,'compensation':origin}
            data['employees'][employee_id]=item
            data['history'].append(o.native.event('compensation.'+action,identity['username'],body.reason,employee_id=employee_id,previous=previous,result=deepcopy(item)))
            if action=='adopt' and origin_problem(o.native,{**row,'data':data},employee_id,item,db):raise Conflict('采用测算的金额或原件无法核对，请保留原记录。')
            o.native.checked_sources(data,source_body,db)
            return data
        def perform(guard):
            checked=o.object_guard(guard,identity,batch_id)
            from people_domain.payroll import SourceCommand
            try:command=SourceCommand(key=o.key(identity,body.key),version=body.version,note=body.reason,confirmed=True,source_fingerprint=value['source_fingerprint'])
            except ValidationError:raise Conflict('请核对本批原资料、办理说明和当前员工来源后再保存。') from None
            with o.context(identity,checked,body.reason):
                result=o.native.change(batch_id,command,'payroll.compensation.'+action,update,payload=[employee_id,action,body.model_dump(mode='json')])
            return {k:result[k] for k in ('id','kind','version')}
        return protected_write(o.auth,o.lock,request,identity,perform,extra_guard=lambda:o.require(identity,write=True))
