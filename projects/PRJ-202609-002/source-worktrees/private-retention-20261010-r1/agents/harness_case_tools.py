"""Owner-selected, short-lived, read-only Harness case tools.

No model, outbound request, raw-file reader or business executor is exposed.
Grants are process-local permissions, not persisted professional approvals.
"""
from hashlib import sha256
import secrets
import time
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from itsdangerous import BadSignature
from pydantic import Field

from agents.conversations import _source_token
from agents.workflow_guide import guide_case
from agents.workflow_history import guide_history
from core.contracts import Input
from core.store import Missing, encoded

DOMAINS=frozenset({'finance','legal','people','admin'})
GRANT_SECONDS=300
SESSION_LIMIT=32
TOTAL_LIMIT=512
MAX_RESPONSE_BYTES=64*1024

class GrantInput(Input):
    case_id:str=Field(pattern=r'^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$')
    case_version:int=Field(ge=1,strict=True)
    confirmed:Literal[True]

class EmptyInput(Input):
    pass

class GuidanceInput(Input):
    source_token:str=Field(pattern=r'^[a-f0-9]{64}$')
    focus:Literal['next','missing','blockers','progress','history']

class PlanInput(Input):
    source_token:str=Field(pattern=r'^[a-f0-9]{64}$')

def bound_source(domain,row):
    basis={'domain':domain,'case_id':row['id'],'native_source_token':_source_token(row)}
    return sha256(encoded(basis).encode('utf-8')).hexdigest()

class HarnessCaseTools:
    def __init__(self,auth,workflows,*,mode,clock=time.time):
        if mode not in {'synthetic-only','production'} or set(workflows)!=DOMAINS or any(s.mode!=mode for s in workflows.values()):
            raise ValueError('selected-case tools require four mode-consistent native services')
        self.auth=auth;self.workflows=workflows;self.mode=mode;self.clock=clock;self.grants={}
        self.router=APIRouter()

        @self.router.post('/api/agents/{domain}/case-tools/grants',dependencies=[Depends(auth.write)])
        def issue(domain:str,body:GrantInput,request:Request):
            return self.issue_owner(request,domain,body.case_id,body.case_version)

        @self.router.post('/api/agents/{domain}/case-tools/grants/{grant_id}/revoke',dependencies=[Depends(auth.write)])
        def revoke(domain:str,grant_id:str,body:EmptyInput,request:Request):
            self._no_query(request);self._domain(domain)
            with auth.lock:
                auth.write(request);binding=self.grants.get(grant_id)
                if binding is None or binding['domain']!=domain or binding['sid']!=request.state.sid:
                    raise HTTPException(404,'没有找到当前登录会话的这项临时授权。')
                binding['revoked']=True
            return {'grant_id':grant_id,'revoked':True}

        @self.router.get('/api/harness-workflows/{domain}/context')
        def context(domain:str,request:Request):
            return self._response(domain,self._selected(domain,request),'context')

        @self.router.post('/api/harness-workflows/{domain}/guidance')
        def guidance(domain:str,body:GuidanceInput,request:Request):
            if body.focus=='history':
                return self._history_response(domain,body,request)
            row=self._selected(domain,request);self._current(domain,row,body.source_token)
            answer=guide_case(row,'请按当前本人选中事项核对',body.focus)['answer']
            return self._response(domain,row,body.focus,answer)

        @self.router.post('/api/harness-workflows/{domain}/plan')
        def plan(domain:str,body:PlanInput,request:Request):
            row=self._selected(domain,request);self._current(domain,row,body.source_token)
            return self._response(domain,row,'plan','请按当前材料和步骤逐项核对；这里只列计划，任何业务办理仍需本人确认。')

    def _domain(self,domain):
        if domain not in DOMAINS:raise HTTPException(404,'没有找到这个职能的选中事项入口。')
        return self.workflows[domain]

    def _history_response(self,domain,body,request):
        engine=self._domain(domain)
        while True:
            self._selected(domain,request)
            with engine._lock():
                if self.auth.lock.acquire(blocking=False):
                    try:
                        row=self._selected(domain,request);self._current(domain,row,body.source_token)
                        guided=guide_history(engine,row['id'])
                        fresh=self._selected(domain,request);self._current(domain,fresh,body.source_token)
                        response=self._response(domain,fresh,'history',guided['answer'])
                        response['evidence']=[{'kind':'workflow_case','id':fresh['id'],'key':'','version':fresh['version']}]
                        response['evidence'] += [{'kind':'workflow_history','id':fresh['id'],
                            'key':item['key'],'version':item['version']} for item in guided['evidence']]
                        if len(encoded(response).encode('utf-8'))>MAX_RESPONSE_BYTES:
                            raise HTTPException(422,'这条事项的历史依据较多，请先打开办理记录逐项核对。')
                        return response
                    finally:
                        self.auth.lock.release()
            with self.auth.lock:
                self._selected(domain,request)

    def issue_owner(self,request,domain,case_id,case_version):
        """Shared owner-only issuer; private session bridge never returns its token."""
        self._no_query(request);engine=self._domain(domain)
        row=engine.case(case_id)
        if row['version']!=case_version:
            raise HTTPException(409,'选中的事项已变化，请刷新并核对后重新授权。')
        with self.auth.lock:
            identity=self.auth.write(request);sid=request.state.sid;now=self.clock()
            self._prune(now)
            if len(self.grants)>=TOTAL_LIMIT or sum(g['sid']==sid for g in self.grants.values())>=SESSION_LIMIT:
                raise HTTPException(429,'临时授权较多，请先撤销不再使用的授权或等待到期。')
            grant_id=str(uuid4())
            binding={'sid':sid,'grant_id':grant_id,'domain':domain,'case_id':row['id'],'scope':'selected-case-read'}
            self.grants[grant_id]={**binding,'actor':identity['username'],'issued_at':now,
                                   'case_version':row['version'],'expires':now+GRANT_SECONDS,'revoked':False}
            token=self.auth.signer.dumps(binding,salt='harness-case-tool')
        return {'format':'function-harness-case-grant/1','grant_id':grant_id,'domain':domain,'case_id':row['id'],
                'case_version':row['version'],'actor':identity['username'],'scope':'selected-case-read',
                'expires_in':GRANT_SECONDS,'token':token,'cloud_allowed':False,'synthetic':self.mode=='synthetic-only'}

    @staticmethod
    def _no_query(request):
        if request.query_params:raise HTTPException(422,'本入口不接受额外选择或查询参数。')

    def _prune(self,now):
        expired=[key for key,g in self.grants.items() if g['revoked'] or g['expires']<=now or g['sid'] not in self.auth.sessions]
        for key in expired:del self.grants[key]

    def _selected(self,domain,request):
        engine=self._domain(domain);self._no_query(request)
        # Do not trust user-supplied forwarding headers as local peer identity.
        if request.client is None or request.client.host not in {'127.0.0.1','::1'} or any(
                name in request.headers for name in ('forwarded','x-forwarded-for','x-real-ip')):
            raise HTTPException(403,'此工具仅供中心主机的本地助手调用。')
        header=request.headers.get('authorization','');binding=None
        try:
            if not header.startswith('Bearer ') or not 32<=len(header[7:])<=2048 or any(c.isspace() for c in header[7:]):
                raise ValueError()
            with self.auth.lock:
                claim=self.auth.signer.loads(header[7:],salt='harness-case-tool',max_age=GRANT_SECONDS)
                if not isinstance(claim,dict) or set(claim)!={'sid','grant_id','domain','case_id','scope'}:raise ValueError()
                grant=self.grants.get(claim['grant_id']);identity=self.auth.sessions.get(claim['sid'])
                if grant is None or identity is None or grant['revoked'] or grant['expires']<=self.clock():raise ValueError()
                if time.time()-identity['at']>28800 or claim['scope']!='selected-case-read':raise ValueError()
                if any(claim[key]!=grant[key] for key in claim):raise ValueError()
                if str(UUID(claim['case_id']))!=claim['case_id']:raise ValueError()
                self.auth.refresh_identity(identity)
                self.auth.check_tool_access(identity, domain)
                binding=dict(claim)
        except (ValueError,TypeError,KeyError,AttributeError,BadSignature):
            raise HTTPException(401,'选中事项的临时授权已失效，请由本人重新选择并授权。') from None
        if binding['domain']!=domain:raise HTTPException(403,'临时授权不属于这个职能，请重新选择。')
        try:
            row=engine.case(binding['case_id'])
            request.state.harness_grant_id=binding['grant_id']
            return row
        except Missing:raise HTTPException(404,'选中的事项已不可读取，请重新核对。') from None

    @staticmethod
    def _current(domain,row,token):
        if not secrets.compare_digest(bound_source(domain,row),token):
            raise HTTPException(409,'材料、办理状态或关联依据已变化，请重新读取当前事项后再核对。')

    @staticmethod
    def _missing_fields(row):
        data=row['data'];definition=data['definition'];fields={f['key']:f for f in definition['materials']}
        missing={f['key']:f for f in row['missing_materials']}
        for step in definition['steps']:
            if data['steps'][step['key']]['status']!='pending' or step.get('optional') or row['applicability'][step['key']]!='active':continue
            for key in step['materials']:
                if not data['materials'].get(key):missing[key]=fields[key]
        for requirement in (row.get('policy_check') or {}).get('requirements',[]):
            if requirement['status']=='missing':missing[requirement['key']]=fields[requirement['key']]
        return [{'key':field['key'],'label':field['label']} for field in missing.values()]

    def _response(self,domain,row,view,answer='这里只读取本人选中事项的当前核对信息，不读取原件或替本人执行业务。'):
        active=row['data']['status']=='active'
        if view=='plan' and not active:
            answer='事项当前不是在办状态；以下只列原步骤结构，不代表可以继续办理或已经完成业务。'
        steps=[{'key':step['key'],'title':step['title'],'status':row['data']['steps'][step['key']]['status'],
                'ready':active and step['key'] in row['ready_steps'],'blockers':list(row['step_checks'][step['key']])}
               for step in row['data']['definition']['steps']]
        evidence=[{'kind':'workflow_case','id':row['id'],'key':'','version':row['version']}]
        evidence += [{'kind':'workflow_step','id':row['id'],'key':s['key'],'version':row['version']} for s in steps]
        value={'format':'function-harness-case-guide/1','domain':domain,'case_id':row['id'],'case_version':row['version'],
               'case_status':row['data']['status'],'source_token':bound_source(domain,row),'synthetic':self.mode=='synthetic-only',
               'mutated':False,'requires_human_confirmation':True,'view':view,'missing_fields':self._missing_fields(row),
               'steps':steps,'evidence':evidence,'answer':answer}
        incident_check = row.get('incident_check')
        if incident_check:
            value['incident_check'] = incident_check
            value['evidence'] += [{'kind': 'workflow_incident', 'id': item['id'],
                                  'key': item['step'] or '', 'version': item['version']}
                                 for item in incident_check['items']]
            if incident_check['unresolved_count'] and view in {'context', 'plan'}:
                value['answer'] = (f"这条流程还有 {incident_check['unresolved_count']} 条异常未核实解决，不能结案。"
                    '请先核对异常、当前材料和实际处理依据；这里列出的原步骤不代表异常已解决或业务已执行。')
        if len(encoded(value).encode('utf-8'))>MAX_RESPONSE_BYTES:
            raise HTTPException(422,'这条事项的核对信息较多，请先在办理页面逐项核对。')
        return value

__all__=['HarnessCaseTools']
