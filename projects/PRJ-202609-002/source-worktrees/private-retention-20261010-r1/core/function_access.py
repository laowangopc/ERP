"""Company function assignments over verified platform actors, no user directory.

Global OPERATOR/REVIEWER roles are ceilings; an explicit function assignment is
also required. ADMIN manages assignments. Server-verified encounters retain only
public identity references, never credentials, token material or session IDs.
"""
from copy import deepcopy
from hashlib import sha256
from uuid import uuid4

from core.attached_store import AttachedStore
from core.store import Conflict,Missing,Store,encoded
from datetime import datetime,timezone

def timestamp():return datetime.now(timezone.utc).isoformat()

PRINCIPAL='erp_function_principal'
ASSIGNMENT='erp_function_assignment'
DOMAINS={'people':'人事','people_private':'人事私密资料','performance':'绩效','payroll':'薪资','employee_finance':'员工资金','legal':'法务','admin':'行政'}
LEVELS={'operator':'经办','reviewer':'审批'}


def public(identity):return {k:deepcopy(identity[k]) for k in ('username','display_name','tenant_id','roles')}


class FunctionAccess:
    def __init__(self,office):
        self.office,self.store,self.auth=office,office.erp.store,office.auth
        self.grants=None  # core.access_grants.AccessRoles, set by OfficePeople

    @staticmethod
    def _require_principal_shape(row):
        data=row.get('data') if isinstance(row,dict) else None
        required=('tenant_id','username','display_name','roles','last_seen','history')
        if not isinstance(data,dict) or row.get('kind')!=PRINCIPAL or any(key not in data for key in required):
            raise Conflict('历史账号身份记录缺少租户、角色或变更历史快照，请保留原记录并核对。')
        if not isinstance(data['roles'],list) or not isinstance(data['history'],list) or not data['username']:
            raise Conflict('历史账号身份记录结构无法确认，请保留原记录并核对。')
        return data

    @staticmethod
    def _require_assignment_shape(row,*,strict=False):
        data=row.get('data') if isinstance(row,dict) else None
        required=('tenant_id','actor','display_name','domain','level','active','history')
        if not isinstance(data,dict) or row.get('kind')!=ASSIGNMENT or any(key not in data for key in required):
            raise Conflict('历史职能岗位记录缺少账号、岗位状态或变更历史快照，请保留原记录并核对。')
        if data['domain'] not in DOMAINS or data['level'] not in LEVELS or type(data['active']) is not bool or not isinstance(data['history'],list):
            raise Conflict('历史职能岗位记录结构无法确认，请保留原记录并核对。')
        if strict and len(data['history'])>=2000:raise Conflict('职能岗位历史较多，请先安排完整归档。')
        return data

    def key(self,identity,key,action):
        return 'office-function:'+sha256(encoded([identity['tenant_id'],identity['username'],action,key]).encode()).hexdigest()

    def _one(self,db,kind,dedupe,table='records'):
        raw=db.execute('SELECT * FROM '+table+' WHERE kind=? AND dedupe=?',(kind,dedupe)).fetchone()
        return Store.row(raw) if raw else None

    def assignment(self,identity,domain,level,db=None):
        if domain not in DOMAINS or level not in LEVELS:raise Conflict('职能岗位不正确，请重新选择。')
        dedupe='function-assignment:'+encoded([identity['tenant_id'],identity['username'],domain,level])
        if db is None:
            with self.store.readonly() as view:return self._one(view,ASSIGNMENT,dedupe)
        participant=AttachedStore(db,self.store)
        return self._one(db,ASSIGNMENT,dedupe,participant.alias+'.records')

    def allows(self,identity,domain,level,db=None):
        if domain not in DOMAINS or level not in LEVELS:raise Conflict('职能岗位不正确，请重新选择。')
        roles=set(identity['roles'])
        if level=='reviewer' and 'REVIEWER' not in roles:return False
        if level=='operator' and not roles&{'ADMIN','OPERATOR'}:return False
        if 'ADMIN' in roles:return True
        row=self.assignment(identity,domain,level,db)
        valid=True
        if row:
            try:self._require_assignment_shape(row)
            except Conflict:valid=False
        if valid and row and row['data'].get('active') is True and row['data'].get('tenant_id')==identity['tenant_id'] \
                and row['data'].get('actor')==identity['username'] and row['data'].get('domain')==domain and row['data'].get('level')==level:
            return True
        # Configurable roles: a grant on this domain with data scope ALL counts as the function post.
        return bool(self.grants is not None and self.grants.role_allows(identity,domain,level,db))

    def require(self,identity,domain,level,db=None):
        if not self.allows(identity,domain,level,db):raise Conflict('当前账号尚无'+DOMAINS[domain]+LEVELS[level]+'岗位，请联系管理员分配。')

    def admin(self,identity):
        self.office.require();self.office.policy.principal(identity)
        if 'ADMIN' not in identity['roles']:raise Conflict('请由管理员维护员工账号关联和职能岗位。')

    def record_self(self,identity,key,*,guard):
        value=public(identity);dedupe='function-principal:'+encoded([identity['tenant_id'],identity['username']])
        def operation(db):
            prior=self._one(db,PRINCIPAL,dedupe)
            if prior:
                self._require_principal_shape(prior)
                if all(prior['data'][k]==value[k] for k in value):return prior
                data={**prior['data'],**value,'last_seen':timestamp(),'history':[*prior['data']['history'],{'at':timestamp(),'identity':value}]}
                if len(data['history'])>2000:raise Conflict('账号关联记录较多，请联系管理员核对归档安排。')
                self.replace(prior,data,'function.principal.refresh',db);return self.store.get(prior['id'],db)
            return self.insert(PRINCIPAL,{**value,'last_seen':timestamp(),'history':[{'at':timestamp(),'identity':value}]},db,dedupe)
        return self.store.command(self.key(identity,key,'record-self'),['function.record-self',value],operation,guard=guard)

    def principals(self,identity):
        self.admin(identity)
        with self.store.readonly() as db:
            result=[]
            for raw in db.execute('SELECT * FROM records WHERE kind=? AND json_extract(data,\'$.tenant_id\')=? ORDER BY rowid DESC LIMIT 5001',(PRINCIPAL,identity['tenant_id'])):
                row=Store.row(raw)
                try:self._require_principal_shape(row)
                except Conflict:continue
                result.append(row)
            return result

    def known(self,actor,tenant,db):
        row=self._one(db,PRINCIPAL,'function-principal:'+encoded([tenant,actor]))
        if not row:raise Missing('该账号尚未登记工作台身份，请让本人登录并打开“员工与人事”后再关联。')
        self._require_principal_shape(row)
        return row

    def change(self,identity,body,*,guard):
        self.admin(identity);v=body.fields
        if set(v)!={'actor','domain','level','active'} or not isinstance(v.get('actor'),str) or not isinstance(v.get('domain'),str) or not isinstance(v.get('level'),str) or v['domain'] not in DOMAINS or v['level'] not in LEVELS or type(v['active']) is not bool:
            raise Conflict('请核对账号、职能岗位和启停状态。')
        def operation(db):
            principal=self.known(v['actor'],identity['tenant_id'],db)
            dedupe='function-assignment:'+encoded([identity['tenant_id'],v['actor'],v['domain'],v['level']]);prior=self._one(db,ASSIGNMENT,dedupe)
            if prior:self._require_assignment_shape(prior,strict=True)
            if (prior['version'] if prior else 0)!=body.version:raise Conflict('职能岗位刚被修改，请刷新后重新核对。')
            event={'at':timestamp(),'actor':public(identity),'reason':body.reason,'active':v['active'],'previous_active':prior['data']['active'] if prior else None}
            data={'tenant_id':identity['tenant_id'],'actor':v['actor'],'display_name':principal['data']['display_name'],'domain':v['domain'],'level':v['level'],
                'active':v['active'],'history':[*prior['data']['history'],event] if prior else [event]}
            if len(data['history'])>2000:raise Conflict('职能岗位历史较多，请先核对归档安排。')
            if prior:self.replace(prior,data,'function.assignment.change',db);return self.store.get(prior['id'],db)
            return self.insert(ASSIGNMENT,data,db,dedupe)
        return self.store.command(self.key(identity,body.key,'assignment'),['function.assignment',public(identity),body.model_dump(mode='json')],operation,guard=guard)

    def assignments(self,identity):
        self.admin(identity)
        with self.store.readonly() as db:
            rows=[Store.row(x) for x in db.execute('SELECT * FROM records WHERE kind=? AND json_extract(data,\'$.tenant_id\')=? ORDER BY rowid DESC LIMIT 5001',(ASSIGNMENT,identity['tenant_id']))]
            if len(rows)>5000:raise Conflict('职能岗位记录较多，请先核对归档安排。')
            result=[]
            for row in rows:
                try:self._require_assignment_shape(row)
                except Conflict:continue
                result.append(row)
            return result

    def insert(self,kind,data,db,dedupe=None):
        object_id=str(uuid4());db.execute('INSERT INTO records VALUES(?,?,?,?,?)',(object_id,kind,1,encoded(data),dedupe));self.store.event(db,object_id,'created',1)
        return self.store.get(object_id,db)

    def replace(self,row,data,action,db):
        changed=db.execute('UPDATE records SET version=?,data=? WHERE id=? AND version=?',(row['version']+1,encoded(data),row['id'],row['version'])).rowcount
        if changed!=1:raise Conflict('岗位记录已更新，请刷新后办理。')
        self.store.event(db,row['id'],action,row['version']+1)
