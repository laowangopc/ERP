"""Private loopback cloud broker; a read capability alone never authorizes upload."""
import json
from fastapi import APIRouter, HTTPException, Request
from pydantic import Field
from core.contracts import Input
from core.store import Conflict
from agents.harness_case_tools import bound_source
from production.model_gateway import ModelGatewayError


class CloudTurn(Input):
    case_id:str=Field(pattern=r'^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$')
    case_version:int=Field(strict=True,ge=1)
    source_token:str=Field(pattern=r'^[a-f0-9]{64}$')
    messages:list[dict]=Field(min_length=1,max_length=512)
    max_tokens:int=Field(default=1024,strict=True,ge=1,le=1024)


class HarnessCloudBroker:
    def __init__(self,sessions):
        self.sessions=sessions;self.tools=sessions.tools;self.router=APIRouter()

        @self.router.post('/api/harness-model/{domain}/chat')
        def chat(domain:str,body:CloudTurn,request:Request):
            row=self.tools._selected(domain,request)
            if row['id']!=body.case_id:raise HTTPException(403,'这次请求不属于选中事项。')
            self.tools._current(domain,row,body.source_token)
            if row['version']!=body.case_version:raise Conflict('事项已变化，请重新读取后继续。')
            with sessions.lock:
                binding=self._binding(domain,request.state.harness_grant_id)
                if binding['model_calls']>=8:raise HTTPException(429,'本轮核对较长，请简化问题后重新提问。')
                wire=json.dumps(body.messages,ensure_ascii=False,allow_nan=False)
                if binding['token'] in wire:raise HTTPException(422,'问题包含受保护信息，请重新填写。')
                binding['model_calls']+=1
            gateway=sessions.model_gateway
            try:
                result=gateway.chat_tools(domain,body.messages,max_tokens=body.max_tokens,allow_cloud=True)
            except ModelGatewayError:
                raise HTTPException(503,'助手暂时未能答复，请稍后重新确认对话。') from None
            # Inference never holds the session/auth/database lock. Recheck
            # the same permission, active turn and source before returning.
            fresh=self.tools._selected(domain,request)
            self.tools._current(domain,fresh,body.source_token)
            if fresh['version']!=body.case_version:raise Conflict('事项已变化，请重新读取后继续。')
            with sessions.lock:
                if self._binding(domain,request.state.harness_grant_id) is not binding:
                    raise Conflict('对话已结束，请重新确认后继续。')
            return {'choices':[{'finish_reason':result.finish_reason,'message':result.message}],
                    'usage':result.usage,'model':result.model}

    def _binding(self,domain,grant_id):
        s=self.sessions
        bindings=[binding for binding in s.bindings.values() if binding['grant_id']==grant_id and binding['domain']==domain]
        if len(bindings)!=1 or s.model_provider!='siliconflow' or not bindings[0]['allow_cloud']:
            raise HTTPException(403,'这条对话尚未允许使用云端助手。')
        binding=bindings[0]
        if not s._live(binding) or binding['starting'] or not binding['busy'] or binding['cancelled']:
            raise Conflict('本轮对话已停止，请重新确认后提问。')
        # Do not read the ledger while holding the manager lock: another
        # in-flight inference may own its audit lock. The gateway enforces
        # accounting outside this lock; only static scope is checked here.
        gateway=s.model_gateway
        if not gateway or gateway.config.provider!='siliconflow' or domain not in gateway.config.cloud_domains:
            raise HTTPException(403,'当前职能尚未启用云端助手。')
        return binding
