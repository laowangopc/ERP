"""Private application authority and immutable approvals; applications are not debt.

Request facts live in the existing finance Store. Current people links and
function assignments are read through verified attached participants.
"""
from copy import deepcopy
from hashlib import sha256
from core import people_authority as people
from core.attached_store import AttachedStore
from core.store import Conflict,Missing,Store,encoded
from core.erp_business.upstream_rules import money,decimal

KIND='erp_employee_advance_request'
DOMAIN='employee_finance'
STATES={'draft':'待完善','returned':'退回核对','pending':'待审批','approved':'已批准','cancelled':'已取消','revocation_pending':'撤销待审批','revoked':'已撤销'}
ACTIONS={'edit','upload','submit','withdraw','approve','return','cancel','revise','request_revoke','approve_revoke','reject_revoke'}
REVIEW={'approve','return','approve_revoke','reject_revoke'}


def digest(value):return sha256(encoded(value).encode()).hexdigest()


class PeopleRead:
    """Only fixed internal SELECTs from people-authority helpers are qualified."""
    def __init__(self,db,alias):self.db,self.alias=db,alias
    def execute(self,sql,args=()):
        import re
        if self.alias!='business_people' or not re.match(r'^\s*SELECT\b',sql,re.I) or re.search(r'\b(?:FROM|JOIN)\s+\w+\.',sql,re.I):raise ValueError('employee advance people read query refused')
        sql=re.sub(r'\b(FROM|JOIN)\s+(records|events|commands)\b',lambda m:m[1]+' '+self.alias+'.'+m[2],sql,flags=re.I)
        return self.db.execute(sql,args)


class EmployeeAdvanceSources:
    def _require_application_shape(self,row,*,approved=False):
        data=row.get('data') if isinstance(row,dict) else None
        required=('tenant_id','fields','status','created_by','originals','history','root_id','replaces_id','fact_editors')
        if not isinstance(data,dict) or row.get('kind')!=KIND or 'replaces_id' not in data or any(data.get(key) is None for key in required if key!='replaces_id'):
            raise Conflict('历史员工借款申请缺少员工、状态、原件或版本关系快照，请保留原记录并核对。')
        if data['status'] not in STATES or not isinstance(data['fields'],dict) or not isinstance(data['originals'],list) or not isinstance(data['history'],list) or not isinstance(data['fact_editors'],list):
            raise Conflict('历史员工借款申请状态或版本结构无法确认，请保留原记录并核对。')
        if approved or data['status']=='approved':
            seal=data.get('approved')
            if (not isinstance(seal,dict) or seal.get('id')!=row['id'] or seal.get('tenant_id')!=data['tenant_id']
                    or not isinstance(seal.get('fields'),dict) or seal.get('root_id')!=data['root_id']
                    or seal.get('replaces_id')!=data['replaces_id'] or not isinstance(seal.get('proofs'),list)
                    or any(not isinstance(proof,dict) or not proof.get('id') for proof in seal.get('proofs') or [])
                    or not isinstance(seal.get('actor'),dict) or not isinstance(seal.get('sha256'),str)):
                raise Conflict('原核准员工借款申请缺少完整审批、原件或版本封存，请保留原记录。')
        return data

    def people_view(self,db):return PeopleRead(db,AttachedStore(db,self.office.people.people).alias)
    def op(self,identity,db=None):return self.functions.allows(identity,DOMAIN,'operator',db)
    def rv(self,identity,db=None):return self.functions.allows(identity,DOMAIN,'reviewer',db)
    def staff(self,identity,db=None):return self.op(identity,db) or self.rv(identity,db)
    def own(self,identity,db):
        row=people.mine(self.people_view(db),identity)
        return row['data']['employee_id'] if row and 'BUSINESS_USER' in identity['roles'] else None
    def employee(self,object_id,identity,db):return people.employee(self.office.people.people,object_id,identity['tenant_id'],self.people_view(db))
    def actor(self,identity):return {k:deepcopy(identity[k]) for k in ('tenant_id','username','display_name','roles')}

    def get(self,object_id,identity,db):
        meta=db.execute("SELECT kind,json_extract(data,'$.tenant_id') AS tenant FROM records WHERE id=?",(object_id,)).fetchone()
        if not meta or meta['kind']!=KIND or meta['tenant']!=identity['tenant_id']:raise Missing('未找到当前账号可查看的员工借款申请。')
        return self.store.get(object_id,db)

    def authority(self,row,identity,db,action):
        self.p.basic(identity);d=self._require_application_shape(row);own=self.own(identity,db)==d['fields'].get('employee_id');staff=self.staff(identity,db)
        if not staff and not own:raise Missing('请查看本人或当前职能岗位范围内的员工借款申请。')
        if action=='read':return 'finance' if staff else 'self'
        if action in REVIEW:
            self.functions.require(identity,DOMAIN,'reviewer',db)
            excluded=set(d['fact_editors'])|{d['created_by']['username'],(d.get('submitted_by') or {}).get('username'),(d.get('revoke_by') or {}).get('username')}
            excluded|=people.subject_actors(self.people_view(db),d['fields']['employee_id'])
            if identity['username'] in excluded:raise Conflict('不能审批本人申请或本人填写、提交的借款资料，请交由其他审批人。')
        elif not self.op(identity,db) and not own:raise Conflict('请由本人或员工资金经办人保存申请。')
        return 'finance' if staff else 'self'

    def allowed(self,row,action):
        state=row['data']['status']
        return action in {'edit','upload','submit','cancel'} and state in {'draft','returned'} or action in {'withdraw','approve','return'} and state=='pending' or action=='revise' and state in {'approved','revoked'} or action=='request_revoke' and state=='approved' or action in {'approve_revoke','reject_revoke'} and state=='revocation_pending'

    def ancestors(self,row,identity,db):
        result=set();parent=row['data']['replaces_id'];f=row['data']['fields']
        while parent:
            if parent in result or len(result)>=100:raise Conflict('原申请更正关系较长或不一致，请先核对完整归档。')
            prior=self.get(parent,identity,db);self.approved(prior)
            if prior['data']['root_id']!=row['data']['root_id'] or prior['data']['fields']['employee_id']!=f['employee_id']:raise Conflict('更正须保留原员工及原申请关系。')
            result.add(parent);parent=prior['data']['replaces_id']
        if not result and row['data']['root_id']!=row['id']:raise Conflict('原申请归属不一致，请保留原记录并核对。')
        return result

    def approved(self,row):
        d=self._require_application_shape(row,approved=True);a=d.get('approved')
        if any(a[k]!=d[k] for k in ('fields','root_id','replaces_id')) or [x.get('id') for x in a['proofs']]!=d['originals'] or a['sha256']!=digest({k:v for k,v in a.items() if k!='sha256'}):raise Conflict('原核准申请内容待核对，请保留原版本。')
        return a

    def approved_current(self,row,identity,db):
        approved=self.approved(row)
        if approved['actor']['username'] in people.subject_actors(self.people_view(db),row['data']['fields']['employee_id']):raise Conflict('原审批账号与申请员工存在本人关联，请保留原版本并交其他审批人重新核对。')
        if row['data']['status']!='approved' or self.shadowed(row,identity,db):raise Conflict('请采用当前未撤销且未被更正的批准申请。')
        source=self.source(row,identity,db)
        if any(source[k]!=approved[k] for k in source):raise Conflict('原申请材料已有变化，请保留原版本并重新核对。')
        return approved

    def family(self,row,identity,db):
        rows=[Store.row(x) for x in db.execute("SELECT * FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.root_id')=? ORDER BY rowid LIMIT 201",(KIND,identity['tenant_id'],row['data']['root_id']))]
        if len(rows)>200:raise Conflict('本申请的更正版本较多，请先安排完整归档。')
        return rows

    def shadowed(self,row,identity,db):return any(row['id'] in self.ancestors(x,identity,db) for x in self.family(row,identity,db) if x['data'].get('approved'))

    def reservation(self,row,identity,db):
        allowed=self.ancestors(row,identity,db);rows=self.family(row,identity,db);shadowed=set()
        for item in rows:
            if item['data'].get('approved'):shadowed|=self.ancestors(item,identity,db)
        if row['data']['replaces_id'] in shadowed:raise Conflict('原申请已有后续批准版本，请从最新版本继续更正。')
        if any(x['id']!=row['id'] and x['id'] not in allowed|shadowed and x['data']['status'] in {'pending','approved','revocation_pending'} for x in rows):raise Conflict('本申请已有待审批或有效更正，请先处理原分支。')

    def source(self,row,identity,db):
        self._require_application_shape(row)
        self.employee(row['data']['fields']['employee_id'],identity,db)
        proofs=[self.files.read(row['id'],x,db)[0] for x in row['data']['originals']]
        if not proofs:raise Conflict('请先上传本申请的用途、金额及还款安排依据。')
        return {'fields':deepcopy(row['data']['fields']),'proofs':proofs,'root_id':row['data']['root_id'],'replaces_id':row['data']['replaces_id']}

    def funding_position(self,row,identity,db):
        from core.employee_advance_funding import application_position
        return application_position(db,row['data']['root_id'],identity['tenant_id'])

    def status_label(self,row,position,superseded=False):
        if row['data']['status']!='approved':return STATES[row['data']['status']]
        if superseded:return '原批准版本已更正'
        if position['funded']>=decimal(row['data']['fields']['amount']):return '已按申请关联发放'
        if position['funded']>0:return '已部分发放'
        return '已批准，发放待审批' if position['reserved'] else '已批准，待付款'

    def funding(self,row,identity,db,mode):
        from core.employee_advance_funding import BINDING,funding_binding_shape
        position=self.funding_position(row,identity,db);items=[];balance=decimal('0');problems=[]
        rows=[Store.row(x) for x in db.execute("SELECT * FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.employee_advance_root_id')=? ORDER BY rowid LIMIT 2001",(BINDING,identity['tenant_id'],row['data']['root_id']))]
        if len(rows)>2000:raise Conflict('本申请发放与更正较多，请先安排完整归档。')
        for item in rows:
            d=item['data']
            if not funding_binding_shape(item):
                problems.append('员工发放原生应收关联历史字段不完整，待核对')
                items.append({'id':item['id'],'code':d.get('document_code','历史发放'),'actual_on':d.get('actual_on',''),'posting_date':d.get('posting_date',''),'amount':d.get('total',''),'active':d.get('active') is True,'remaining':None,'loan_status':'待核对'})
                continue
            loan=self.store.get(d['obligation_id'],db)
            link=loan['data'].get('office_employee_advance') or {}
            if loan['kind']!='obligation' or link.get('tenant_id')!=identity['tenant_id'] or link.get('employee_advance_root_id')!=row['data']['root_id'] or link.get('document_id')!=d['document_id'] or loan['data']['facts'].get('employee_id')!=row['data']['fields']['employee_id']:raise Missing('原员工应收归属待核对，请保留原申请。')
            detail=self.finance.obligations.detail(loan,db) if d['active'] else None
            if detail and detail['problems']:problems.append('原员工应收的材料或归还记录待重新核对。')
            if detail and not detail['problems']:balance+=decimal(detail['remaining'])
            value={'id':item['id'],'code':d['document_code'],'actual_on':d['actual_on'],'posting_date':d['posting_date'],'amount':d['total'],'active':d['active'],
                'remaining':detail['remaining'] if detail and not detail['problems'] else None,'loan_status':loan['data']['status']}
            if mode=='finance':value.update(document_id=d['document_id'],obligation_id=loan['id'],journal_id=d['journal_id'])
            items.append(value)
        result={'reserved':money(position['reserved']),'funded':money(position['funded']),'current_linked_outstanding':None if problems else money(balance),'items':items,'problems':list(dict.fromkeys(problems)),
            'scope':'仅列本申请家族已关联的发放和员工应收；未归属的旧借款不按零余额认定。'}
        result['sha256']=digest(result);return result

    def present(self,row,identity,db):
        mode=self.authority(row,identity,db,'read');d=deepcopy(row['data']);actions=[]
        if d.get('approved'):self.approved(row)
        for action in ACTIONS:
            if not self.allowed(row,action):continue
            try:self.authority(row,identity,db,action);actions.append(action)
            except (Conflict,Missing):pass
        originals=[]
        for ref in d['originals']:
            visible=mode=='finance'
            try:
                meta=self.store.get(ref,db);visible=visible or meta['data'].get('employee_visible') is True
                if not visible:continue
                meta=self.files.read(row['id'],ref,db)[0]
                originals.append({k:meta[k] for k in ('id','filename','mime','size','sha256','employee_visible')} if mode=='self' else meta)
            except (Conflict,Missing):
                if visible:originals.append({'id':ref,'error':'原件待核对，请保留原件。'})
        if mode=='self':
            d={k:d[k] for k in ('fields','status','root_id','replaces_id','employee','history')}
            d['history']=[{'action':x['action'],'at':x['at'],'previous_version':x['previous_version'],'previous_fields':deepcopy(x['previous']['fields']),'previous_status':x['previous']['status']} for x in d['history']]
        superseded=self.shadowed(row,identity,db);position=self.funding_position(row,identity,db)
        if superseded:actions=[x for x in actions if x not in {'revise','request_revoke'}]
        if position['reserved']+position['funded']:actions=[x for x in actions if x not in {'request_revoke','approve_revoke'}]
        return {'id':row['id'],'version':row['version'],'data':d,'mode':mode,'actions':sorted(actions),'originals':originals,'superseded':superseded,
            'status_label':self.status_label(row,position,superseded),'funding':self.funding(row,identity,db,mode),
            'financial_stage':'批准申请与实际付款分别记录；本申请员工应收按已关联实际发放、归还和核销核对。'}
