"""Manual finance account identities; no bank authentication, balance or transfer.

Names may change, but a registered account's matching key never changes. Existing
free-text accounts are not rewritten or merged. Pausing stops new selection and
does not invalidate already recorded money or the original statement evidence.
"""
from copy import deepcopy
from datetime import datetime, timezone
from typing import Literal
from uuid import uuid4
from fastapi import APIRouter, Depends
from pydantic import Field, field_validator
from core.contracts import Input, Command
from core.store import Conflict, Missing, encoded
from core.erp_office_policy import OfficePolicy, actor_snapshot

KIND = 'finance_account'
PREFIX = 'acct:'

def now():return datetime.now(timezone.utc).isoformat()

def selection_payload(value):
    """Leave legacy input bytes/command shape intact, including parent_id=None."""
    value = deepcopy(value)
    if value.get('account_id') is None and value.get('account_version') is None:
        value.pop('account_id', None); value.pop('account_version', None)
    return value

def selection_facts(value):
    value = selection_payload(value)
    value.pop('account_version', None)
    return value

def paired_selection(identifier, version):
    if (identifier is None) != (version is None):
        raise ValueError('请选择账户的当前资料后重试。')

class AccountCreate(Input):
    key: str = Field(min_length=8, max_length=128)
    code: str = Field(pattern=r'^[A-Za-z][A-Za-z0-9_-]{1,31}$')
    name: str = Field(min_length=2, max_length=80)
    bank: str = Field(default='', max_length=80)
    tail: str = Field(default='', pattern=r'^(?:[0-9]{4})?$')
    currency: Literal['CNY'] = 'CNY'
    note: str = Field(min_length=2, max_length=500)
    confirmed: Literal[True]
    synthetic: bool = False

    @field_validator('name','bank','note')
    @classmethod
    def printable(cls, value):
        if any(ord(c)<32 or ord(c)==127 for c in value):
            raise ValueError('请填写可读的账户名称和说明。')
        return value

class AccountAction(Command):
    note: str = Field(min_length=2, max_length=500)
    confirmed: Literal[True]

class AccountRename(AccountAction):
    name: str = Field(min_length=2, max_length=80)

    @field_validator('name')
    @classmethod
    def printable(cls, value):
        return AccountCreate.printable(value)

class FinanceAccounts:
    def __init__(self, finance, auth):
        self.finance, self.store, self.lock = finance, finance.store, finance.lock
        self.office_policy=OfficePolicy(auth)
        self.router = APIRouter(prefix='/accounts', dependencies=[Depends(auth.read)])
        @self.router.get('')
        def listing():return self.store.list(KIND)
        @self.router.get('/{identifier}')
        def detail(identifier: str):
            with self.lock, self.store.connect() as db:return self.account(identifier, db)
        @self.router.post('')
        def create(body: AccountCreate, identity=Depends(auth.write)):
            return self.create(body, identity['username'])
        def register(action, model):
            @self.router.post('/{identifier}/'+action)
            def change(identifier: str, body: model, identity=Depends(auth.write)):
                return self.change(identifier, action, body, identity['username'])
        register('rename', AccountRename)
        register('pause', AccountAction)
        register('resume', AccountAction)

    def account(self, identifier, db):
        row = self.store.get(str(identifier), db)
        if row['kind'] != KIND:raise Missing('未找到这个财务账户，请重新选择。')
        return row

    def create(self, body, actor, *, guard=None, office_identity=None):
        guard=self.office_policy.guarded_finance(office_identity,actor,guard,account_admin=True)
        if self.store.mode=='synthetic-only' and (not body.synthetic or not body.name.startswith('测试')):
            raise ValueError('测试工作区只登记测试账户，名称请以“测试”开头。')
        if self.store.mode=='production' and body.synthetic:
            raise ValueError('当前为真实工作区，请勿混入测试账户。')
        code = body.code.upper()
        def operation(db):
            self.office_policy.finance(office_identity,actor=actor,account_admin=True)
            if db.execute('SELECT 1 FROM records WHERE dedupe=?', ('finance-account:'+code,)).fetchone():
                raise Conflict('这个账户编号已经登记，请查看原账户；不要重复登记。')
            identifier = str(uuid4())
            current = {'code':code,'name':body.name,'bank':body.bank,'tail':body.tail,
                       'currency':'CNY','match_key':PREFIX+identifier,'status':'active'}
            history = {'action':'create','actor':actor,'at':now(),'note':body.note,
                       'before':None,'after':deepcopy(current)}
            data = {**current,'history':[history]}
            if self.office_policy.active():
                data['office_tenant_id']=office_identity['tenant_id']
                history['actor_identity']=actor_snapshot(office_identity)
            db.execute('INSERT INTO records VALUES(?,?,?,?,?)',
                       (identifier,KIND,1,encoded(data),'finance-account:'+code))
            self.store.event(db,identifier,'created',1)
            return self.store.get(identifier,db)
        with self.lock:
            return self.store.command(body.key,['finance-account.create',body.model_dump(mode='json'),actor],operation,guard=guard)

    def change(self, identifier, action, body, actor, *, guard=None, office_identity=None):
        hint=None
        if self.office_policy.active():
            with self.lock,self.store.connect() as db:hint=self.account(identifier,db)
        guard=self.office_policy.guarded_finance(office_identity,actor,guard,account_admin=True,row=hint)
        def mutate(row, db):
            self.office_policy.finance(office_identity,actor=actor,account_admin=True,row=row)
            self.account(identifier,db)
            data = deepcopy(row['data'])
            if len(data['history'])>=1000:raise Conflict('该账户的办理记录已达上限，请保留资料后人工核对。')
            before = {name:value for name,value in data.items() if name!='history'}
            if action=='rename':
                if self.store.mode=='synthetic-only' and not body.name.startswith('测试'):
                    raise ValueError('测试账户名称请以“测试”开头。')
                if body.name==data['name']:raise Conflict('账户名称没有变化，无需重复保存。')
                data['name'] = body.name
            elif action=='pause':
                if data['status']!='active':raise Conflict('该账户已暂停，请查看原记录。')
                data['status'] = 'paused'
            elif action=='resume':
                if data['status']!='paused':raise Conflict('该账户正在使用，无需恢复。')
                data['status'] = 'active'
            else:raise ValueError('不支持这个账户办理动作。')
            data['history'].append({'action':action,'actor':actor,'at':now(),'note':body.note,
                'before':before,'after':{name:value for name,value in data.items() if name!='history'}})
            if self.office_policy.active():data['history'][-1]['actor_identity']=actor_snapshot(office_identity)
            return data
        with self.lock:
            return self.store.change(identifier,body.version,'finance-account.'+action,body.key,
                                     [body.model_dump(mode='json'),actor],mutate,guard=guard)

    def resolve(self, value, db):
        """Validate new selection in the same transaction as the business write."""
        identifier, version = value.get('account_id'), value.get('account_version')
        paired_selection(identifier, version)
        if identifier is None:
            if str(value.get('account','')).casefold().startswith(PREFIX):
                raise ValueError('请从财务账户中选择，不能手填账户标识。')
            return None
        row = self.account(identifier,db)
        data = row['data']
        if self.office_policy.active() and data.get('office_tenant_id',self.office_policy.auth.provider.tenant_id)!=self.office_policy.auth.provider.tenant_id:
            raise Conflict('所选账户不属于当前工作区，请返回列表重新选择。')
        if row['version']!=version:raise Conflict('账户资料已更新，请重新选择后核对。')
        if data['status']!='active':raise Conflict('该账户已暂停，请选择仍在使用的账户。')
        if value.get('account')!=data['match_key'] or value.get('currency','CNY')!=data['currency']:
            raise Conflict('所选账户与填写内容不一致，请重新选择。')
        return {'id':row['id'],'version':row['version'],**{k:v for k,v in data.items() if k!='history'}}

    @staticmethod
    def check_snapshot(snapshot, facts):
        if not facts.get('account_id'):
            if snapshot is not None:raise Conflict('账户依据与资金事实不一致，请保留资料并核对。')
            return
        if (not isinstance(snapshot,dict) or snapshot.get('id')!=facts['account_id']
            or snapshot.get('match_key')!=facts['account'] or facts['account']!=PREFIX+facts['account_id']
            or snapshot.get('currency')!=facts['currency'] or type(snapshot.get('version')) is not int
            or snapshot['version']<1):
            raise Conflict('账户依据与资金事实不一致，请保留资料并核对。')
