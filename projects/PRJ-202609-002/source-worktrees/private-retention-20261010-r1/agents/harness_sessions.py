"""Owner-selected native Harness sessions; advisory only, domain-local history.

Workers and capabilities are ephemeral. SDK events are private history, not a
business projection, approval, browser token or permission to reopen a worker.
No database transaction or manager lock is held during model inference.
"""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from threading import RLock
import time
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Query
from pydantic import Field

from agents.harness_case_tools import DOMAINS, EmptyInput, bound_source
from agents.harness_process import HarnessUnavailable
from agents.harness_step_candidate import preview_candidate
from core.contracts import Input
from core.store import Store, Missing, Conflict, encoded

UUID_PATTERN=r'^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$'
MAX_TURNS=30
MAX_SEED_BYTES=512*1024

class SessionCreate(Input):
    case_id:str=Field(pattern=UUID_PATTERN)
    case_version:int=Field(ge=1,strict=True)
    confirmed:Literal[True]
    key:str=Field(min_length=8,max_length=128)
    synthetic:bool=Field(strict=True)
    allow_cloud:bool=Field(default=False,strict=True)

class SessionResume(Input):
    version:int=Field(ge=1,strict=True)
    case_version:int=Field(ge=1,strict=True)
    confirmed:Literal[True]
    key:str=Field(min_length=8,max_length=128)
    synthetic:bool=Field(strict=True)
    allow_cloud:bool=Field(default=False,strict=True)

class SessionTurn(Input):
    version:int=Field(ge=1,strict=True)
    key:str=Field(min_length=8,max_length=128)
    question:str=Field(min_length=2,max_length=2000)
    synthetic:bool=Field(strict=True)

class HarnessSessions:
    def __init__(self,root,auth,tools,*,mode,factory=None,model_gateway=None):
        if factory is not None and not callable(factory):raise ValueError('explicit worker factory required')
        self.root=Path(root);self.auth=auth;self.tools=tools;self.mode=mode;self.factory=factory
        self.model_provider=getattr(factory,'model_provider','local')
        if self.model_provider not in {'local','siliconflow'}:raise ValueError('unsupported Harness model route')
        self.model_gateway=model_gateway
        if self.model_provider=='siliconflow' and hasattr(factory,'config'):
            if not model_gateway or factory.config.model_id!=model_gateway.config.reasoning_model:
                raise ValueError('Harness cloud model must match the audited gateway model')
        self.lock=RLock();self.stores={};self.bindings={};self.router=APIRouter()

        @self.router.get('/api/agents/harness/status',dependencies=[Depends(auth.read)])
        def status(request:Request):
            tools._no_query(request)
            return {'configured':self.factory is not None,'read_only':True,
                'model_provider':self.model_provider,'requires_cloud_consent':self.model_provider=='siliconflow',
                'allowed_cloud_domains':list(model_gateway.config.cloud_domains) if model_gateway and self.model_provider=='siliconflow' else [],'message':
                '选择一条办理事项，确认后向助手提问。' if self.factory is not None else
                '对话助手尚未配置。你仍可核对记录，或在流程页继续办理。'}

        @self.router.get('/api/agents/{domain}/harness-conversations',dependencies=[Depends(auth.read)])
        def history(domain:str,request:Request,case_id:str=Query(pattern=UUID_PATTERN)):
            if set(request.query_params)!={'case_id'} or len(request.query_params.getlist('case_id'))!=1:
                raise HTTPException(422,'请只选择一条办理事项。')
            self.reap();tools._domain(domain).case(case_id)
            store=self._store(domain,create=False)
            if store is None:return []
            return [self._present(domain,row,request.state.sid) for row in store.list('harness_conversation')
                    if row['data']['case_id']==case_id]

        @self.router.post('/api/agents/{domain}/harness-conversations',dependencies=[Depends(auth.write)])
        def start(domain:str,body:SessionCreate,request:Request):
            self._check(request,domain,body.synthetic);self._configured();self.reap()
            self._model_consent(domain,body.allow_cloud)
            case=tools._domain(domain).case(body.case_id)
            self._case_version(case,body.case_version)
            data={'case_id':case['id'],'actor':'admin','synthetic':body.synthetic,'turns':[],'sdk_events':[]}
            if self.model_provider=='siliconflow':data['cloud_processing']=True
            with self.lock:
                store=self._store(domain)
                prior=self._prior(store,body.key,['create','harness_conversation',data,None])
                if prior is not None:return self._present(domain,prior,request.state.sid)
                self._capacity(request.state.sid)
                row=store.create('harness_conversation',data,body.key)
                binding=self._reserve(request,domain,row,body.case_version,allow_cloud=body.allow_cloud)
            self._launch(domain,row,binding)
            return self._present(domain,row,request.state.sid)

        @self.router.get('/api/agents/{domain}/harness-conversations/{conversation_id}',dependencies=[Depends(auth.read)])
        def get(domain:str,conversation_id:str,request:Request):
            self._check(request,domain);self.reap()
            return self._present(domain,self._stored(domain,conversation_id),request.state.sid)

        @self.router.post('/api/agents/{domain}/harness-conversations/{conversation_id}/resume',dependencies=[Depends(auth.write)])
        def resume(domain:str,conversation_id:str,body:SessionResume,request:Request):
            self._check(request,domain,body.synthetic);self._configured();self.reap()
            self._model_consent(domain,body.allow_cloud)
            with self.lock:
                row=self._stored(domain,conversation_id);store=self._store(domain)
                payload=[body.case_version,body.synthetic,True]
                if self.model_provider=='siliconflow':payload.append('siliconflow')
                prior=self._prior(store,body.key,[conversation_id,body.version,'harness.resume',payload])
                if prior is not None:return self._present(domain,prior,request.state.sid)
                if conversation_id in self.bindings:raise Conflict('这条对话正在使用，请先在原页面结束对话。')
                self._case_version(tools._domain(domain).case(row['data']['case_id']),body.case_version)
                self._capacity(request.state.sid)
                row=store.change(conversation_id,body.version,'harness.resume',body.key,payload,lambda current,db:current['data'])
                binding=self._reserve(request,domain,row,body.case_version,allow_cloud=body.allow_cloud)
            self._launch(domain,row,binding)
            return self._present(domain,row,request.state.sid)

        @self.router.post('/api/agents/{domain}/harness-conversations/{conversation_id}/turns',dependencies=[Depends(auth.write)])
        def ask(domain:str,conversation_id:str,body:SessionTurn,request:Request):
            self._check(request,domain,body.synthetic);self._configured();self.reap()
            payload=[body.question,body.synthetic];sid=request.state.sid
            with self.lock:
                row=self._stored(domain,conversation_id);store=self._store(domain)
                prior=self._prior(store,body.key,[conversation_id,body.version,'harness.turn',payload])
                if prior is not None:return self._present(domain,prior,sid)
                if row['version']!=body.version:raise Conflict('对话已更新，请刷新后继续。')
                if len(row['data']['turns'])>=MAX_TURNS:raise Conflict('这条对话已较长，请开始新对话继续核对。')
                binding=self._owned(conversation_id,domain,sid)
                if binding['busy']:raise Conflict('助手正在答复，请等待或点击停止。')
                binding['busy']=True;binding['cancelled']=False;binding['model_calls']=0;worker=binding['worker']
                case_before_ask=self.tools._domain(domain).case(row['data']['case_id'])
            try:
                result=worker.ask(body.question)
                if result=={'status':'cancelled-before-turn'} and binding['cancelled']:
                    # No SDK turn was opened. Preserve the last actual SDK log;
                    # the cancellation receipt uses the pre-request projection.
                    result={'status':'cancelled','answer':'','events':deepcopy(row['data']['sdk_events']),
                            'source_token':bound_source(domain,case_before_ask),'case_version':case_before_ask['version']}
                self._validate_result(result,binding)
                with self.lock:
                    if self.bindings.get(conversation_id) is not binding or not self._live(binding):
                        raise Conflict('对话已结束或授权已到期，请重新确认后继续。')
                    if binding['cancelled']:
                        # A late stop never lets a racing completed answer appear as an unstopped success.
                        result={**result,'status':'cancelled','answer':''}
                    def save(current,db):
                        data=deepcopy(current['data'])
                        data['turns'].append({'question':body.question,'answer':result['answer'],'status':result['status'],
                            'source_token':result['source_token'],'case_version':result['case_version']})
                        data['sdk_events']=result['events']
                        if len(encoded(data).encode('utf-8'))>1024*1024:raise ValueError('这条对话已较长，请开始新对话。')
                        return data
                    row=store.change(conversation_id,body.version,'harness.turn',body.key,payload,save)
                    binding['busy']=False
                return self._present(domain,row,sid)
            except HarnessUnavailable:
                self._drop(conversation_id,binding)
                raise HTTPException(503,'助手暂时未能答复，问题尚未保存。请重新确认对话后再试。') from None
            except BaseException:
                self._drop(conversation_id,binding);raise
            finally:
                with self.lock:binding['busy']=False

        @self.router.post('/api/agents/{domain}/harness-conversations/{conversation_id}/cancel',dependencies=[Depends(auth.write)])
        def cancel(domain:str,conversation_id:str,body:EmptyInput,request:Request):
            self._check(request,domain);self.reap();self._stored(domain,conversation_id)
            with self.lock:
                binding=self._owned(conversation_id,domain,request.state.sid)
                if binding['busy']:binding['cancelled']=True;binding['worker'].cancel()
            return {'stopped':True}

        @self.router.post('/api/agents/{domain}/harness-conversations/{conversation_id}/close',dependencies=[Depends(auth.write)])
        def close(domain:str,conversation_id:str,body:EmptyInput,request:Request):
            self._check(request,domain);self._stored(domain,conversation_id)
            with self.lock:
                binding=self.bindings.get(conversation_id)
                if binding and (binding['domain']!=domain or binding['sid']!=request.state.sid):
                    raise HTTPException(404,'这条对话未在当前页面开启，请回到原页面结束。')
            if binding:self._drop(conversation_id,binding)
            return {'closed':True,'history_kept':True}

    def _check(self,request,domain,synthetic=None):
        self.tools._no_query(request);self.tools._domain(domain)
        if synthetic is not None and synthetic!=(self.mode=='synthetic-only'):
            raise ValueError('请在当前工作区使用对应资料，不要混用测试与正式记录。')

    def _configured(self):
        if self.factory is None:raise HTTPException(503,'对话助手尚未配置，请先使用记录核对或流程办理。')

    def _model_consent(self,domain,allow_cloud):
        if self.model_provider=='siliconflow':
            gateway=self.model_gateway
            if (allow_cloud is not True or gateway is None or gateway.config.provider!='siliconflow'
                    or domain not in gateway.config.cloud_domains or not gateway.usage_status()['controls_ready']):
                raise HTTPException(403,'请确认本条对话可以使用云端助手，并检查该职能是否已启用。')
        elif allow_cloud:
            raise HTTPException(422,'当前使用本机助手，请取消云端选项后继续。')

    @staticmethod
    def _case_version(case,version):
        if case['version']!=version:raise Conflict('选中的事项已变化，请刷新并核对后再继续。')

    def _store(self,domain,create=True):
        self.tools._domain(domain)
        with self.lock:
            if domain not in self.stores:
                path=self.root/domain/'agent-conversations'
                if not create and not (path/('test.sqlite3' if self.mode=='synthetic-only' else 'records.sqlite3')).exists():return None
                self.stores[domain]=Store(path,domain,mode=self.mode,namespace='agent_conversation')
            return self.stores[domain]

    def _stored(self,domain,conversation_id):
        store=self._store(domain,create=False)
        if store is None:raise Missing('没有找到这条对话，请重新选择。')
        row=store.get(conversation_id)
        if row['kind']!='harness_conversation':raise Missing('没有找到这条对话，请重新选择。')
        return row

    @staticmethod
    def _prior(store,key,payload):
        with store.connect() as db:
            prior=db.execute('SELECT fingerprint,result FROM commands WHERE key=?',(key,)).fetchone()
        if prior is None:return None
        if prior['fingerprint']!=sha256(encoded(payload).encode('utf-8')).hexdigest():
            raise Conflict('这次提问或选择已改变，请刷新后重试。')
        return json.loads(prior['result'])

    def _capacity(self,sid):
        if len(self.bindings)>=16 or sum(b['sid']==sid for b in self.bindings.values())>=4:
            raise HTTPException(429,'已开启多条对话，请先结束不再使用的对话。')

    def _reserve(self,request,domain,row,case_version,*,allow_cloud=False):
        permission=self.tools.issue_owner(request,domain,row['data']['case_id'],case_version)
        binding={'sid':request.state.sid,'domain':domain,'case_id':row['data']['case_id'],
                 'grant_id':permission['grant_id'],'token':permission['token'],'worker':None,
                 'busy':True,'starting':True,'cancelled':False,
                 'allow_cloud':self.model_provider=='siliconflow' and allow_cloud is True,'model_calls':0}
        self.bindings[row['id']]=binding
        return binding

    def _launch(self,domain,row,binding):
        worker=None
        try:
            worker=self.factory({'domain':domain,'case_id':binding['case_id'],'conversation_id':row['id'],
                                 'token':binding['token'],'synthetic':self.mode=='synthetic-only',
                                 **({'model_provider':'siliconflow'} if binding['allow_cloud'] else {}),
                                 'seed':deepcopy(row['data']['sdk_events'])})
            with self.lock:
                if self.bindings.get(row['id']) is not binding or not self._live(binding) or not worker.alive:
                    raise HarnessUnavailable()
                binding.update(worker=worker,busy=False,starting=False)
        except Exception:
            if worker:worker.close()
            self._drop(row['id'],binding)
            raise HTTPException(503,'对话助手未能启动，历史记录仍保留。请稍后重新确认。') from None

    def _live(self,binding):
        with self.auth.lock:
            grant=self.tools.grants.get(binding['grant_id']);identity=self.auth.sessions.get(binding['sid'])
            if identity:
                try:
                    self.auth.refresh_identity(identity)
                    self.auth.check_tool_access(identity,binding['domain'])
                except HTTPException:
                    return False
            return bool(grant and not grant['revoked'] and grant['expires']>self.tools.clock() and
                        grant['sid']==binding['sid'] and grant['domain']==binding['domain'] and
                        grant['case_id']==binding['case_id'] and identity and time.time()-identity['at']<28800)

    def _owned(self,conversation_id,domain,sid):
        binding=self.bindings.get(conversation_id)
        if not binding or binding['sid']!=sid or binding['domain']!=domain or not self._live(binding):
            raise Conflict('对话未在当前页面开启或授权已到期，请重新确认后继续。')
        if binding['starting'] or binding['worker'] is None:raise Conflict('助手正在开启，请稍后再试。')
        return binding

    @staticmethod
    def _validate_result(result,binding):
        if not isinstance(result,dict) or set(result)!={'status','answer','events','source_token','case_version'}:
            raise HarnessUnavailable()
        import re
        if (result['status'] not in {'completed','cancelled'} or not isinstance(result['answer'],str) or
            len(result['answer'])>8000 or (result['status']=='completed' and not result['answer']) or
            (result['status']=='cancelled' and result['answer']) or
            type(result['case_version']) is not int or result['case_version']<1 or
            not isinstance(result['source_token'],str) or not re.fullmatch('[a-f0-9]{64}',result['source_token']) or
            not isinstance(result['events'],list) or len(result['events'])>2048):raise HarnessUnavailable()
        raw=encoded(result)
        if len(encoded(result['events']).encode('utf-8'))>MAX_SEED_BYTES or binding['token'] in raw:
            raise HarnessUnavailable()

    def _present(self,domain,row,sid):
        case=self.tools._domain(domain).case(row['data']['case_id']);source=bound_source(domain,case)
        turns=[]
        for turn in row['data']['turns']:
            turns.append({k:v for k,v in turn.items() if k!='source_token'})
            turns[-1]['needs_recheck']=turn['source_token']!=source
        with self.lock:
            binding=self.bindings.get(row['id']);live=bool(binding and self._live(binding))
            active=bool(live and binding['sid']==sid and not binding['starting'])
            expires=0
            if active:
                with self.auth.lock:expires=max(0,int(self.tools.grants[binding['grant_id']]['expires']-self.tools.clock()))
            busy=bool(active and binding['busy']);elsewhere=bool(live and binding['sid']!=sid)
        for index, turn in enumerate(row['data']['turns']):
            suggestion = preview_candidate(turn, domain, case, latest=index == len(turns) - 1, active=active and not busy)
            if suggestion is not None: turns[index]['step_suggestion'] = suggestion
        return {'id':row['id'],'version':row['version'],'kind':'harness_conversation','domain':domain,
                'case':{'id':case['id'],'title':case['data']['title'],'version':case['version'],'status':case['data']['status']},
                'turns':turns,'active':active,'busy':busy,'active_elsewhere':elsewhere,'expires_in':expires,
                'read_only':True,'synthetic':self.mode=='synthetic-only',
                **({'cloud_processing':bool(active and binding['allow_cloud'])} if self.model_provider=='siliconflow' else {})}

    def _drop(self,conversation_id,binding):
        with self.lock:
            if self.bindings.get(conversation_id) is binding:self.bindings.pop(conversation_id)
            with self.auth.lock:
                grant=self.tools.grants.get(binding['grant_id'])
                if grant:grant['revoked']=True
            worker=binding['worker']
        if worker:worker.cancel();worker.close()

    def reap(self):
        with self.lock:
            expired=[(key,b) for key,b in self.bindings.items() if not self._live(b) or
                     (b['worker'] is not None and not b['worker'].alive)]
        for key,binding in expired:self._drop(key,binding)

    def close_sid(self,sid):
        with self.lock:owned=[(key,b) for key,b in self.bindings.items() if b['sid']==sid]
        for key,binding in owned:self._drop(key,binding)

    def close_all(self):
        with self.lock:owned=list(self.bindings.items())
        for key,binding in owned:self._drop(key,binding)
