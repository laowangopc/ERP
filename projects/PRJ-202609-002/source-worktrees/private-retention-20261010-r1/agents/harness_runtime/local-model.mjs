/** Bounded protocol codec. Local weights or an explicitly authorized cloud broker; never a vendor key. */
import {httpAbort} from './http-abort.mjs';
export function localOrigin(value){
  const match=typeof value==='string'&&value.match(/^http:\/\/127\.0\.0\.1:(\d{2,5})$/);
  if(!match||Number(match[1])<1024||Number(match[1])>65535)throw new Error('Explicit same-host model origin required');
  return value;
}
function messagesOf(request){
  const messages=request.system?[{role:'system',content:request.system}]:[];
  for(const message of request.messages){
    const content=message.content.filter(block=>block.type==='text').map(block=>block.text).join('\n');
    const calls=message.content.filter(block=>block.type==='tool-call');
    const results=message.content.filter(block=>block.type==='tool-result');
    if(message.role==='assistant')messages.push({role:'assistant',content:content||null,
      ...(calls.length?{tool_calls:calls.map(block=>({id:block.id,type:'function',
        function:{name:block.name,arguments:block.arguments}}))}:{})});
    else if(content)messages.push({role:'user',content});
    for(const block of results)messages.push({role:'tool',tool_call_id:block.toolCallId,
      content:JSON.stringify({isError:block.isError,content:block.content})});
  }
  return messages;
}
export function localAdapterClass(LlmAdapter){return class LocalCaseModel extends LlmAdapter {
  constructor({origin,model,domain}){super();this.origin=localOrigin(origin);
    if(!/^[A-Za-z0-9][A-Za-z0-9._/:-]{0,127}$/.test(model))throw new Error('Explicit local model required');
    this.model=model;this.domain=domain;this.calls=0;this.provider='selected-local';}
  reset(){this.calls=0;}
  async requestModel(body,signal){
    return fetch(this.origin+'/v1/chat/completions',{method:'POST',redirect:'error',signal,
      headers:{'content-type':'application/json',accept:'application/json'},body});
  }
  async *stream(request){
    if(request.provider!==this.provider||request.model!==this.model||++this.calls>8)
      throw new Error('Bounded selected-case model call required');
    const expected=['context','guidance','plan'].map(operation=>this.domain+'.case_'+operation);
    if(request.tools?.length!==3||request.tools.some(tool=>!expected.includes(tool.name)))
      throw new Error('Only three selected-case schemas are permitted');
    const body=JSON.stringify({model:this.model,temperature:0,max_tokens:Math.min(request.maxTokens??1024,1024),
      stream:false,messages:messagesOf(request),tools:request.tools.map(tool=>({type:'function',function:tool})),
      parallel_tool_calls:false});
    if(Buffer.byteLength(body)>512*1024)throw new Error('Selected-case context is too long');
    const deadline=httpAbort(request.signal,15000),signal=deadline.signal;
    try{
    let response;
    try{response=await this.requestModel(body,signal);}
    catch{throw new Error('Local model request unavailable');}
    if(response.status!==200||!response.headers.get('content-type')?.startsWith('application/json'))
      throw new Error('Local model response unavailable');
    const reader=response.body?.getReader();if(!reader)throw new Error('Local model response unavailable');
    const chunks=[];let length=0,value;
    try{while(true){const part=await reader.read();if(part.done)break;length+=part.value.length;
      if(length>65536){await reader.cancel();throw new Error('oversized');}chunks.push(part.value);}
      const bytes=new Uint8Array(length);let offset=0;for(const chunk of chunks){bytes.set(chunk,offset);offset+=chunk.length;}
      value=JSON.parse(new TextDecoder('utf-8',{fatal:true}).decode(bytes));
    }catch{throw new Error('Local model response invalid');}finally{reader.releaseLock();}
    if(!Array.isArray(value.choices)||value.choices.length!==1)throw new Error('Local model response invalid');
    const choice=value.choices[0],message=choice.message;
    if(!message||message.role!=='assistant'||(message.content!==null&&typeof message.content!=='string'))
      throw new Error('Local model message invalid');
    const blocks=[];
    if(message.content){if(message.content.length>8000)throw new Error('Local model text too long');
      blocks.push({type:'text',text:message.content});}
    if(message.tool_calls!==undefined){
      if(!Array.isArray(message.tool_calls)||message.tool_calls.length>3)throw new Error('Local model tools invalid');
      for(const tool of message.tool_calls){
        if(tool.type!=='function'||typeof tool.id!=='string'||!tool.id||tool.id.length>128||
           !/^[A-Za-z0-9_.-]{1,100}$/.test(tool.function?.name??'')||
           typeof tool.function.arguments!=='string'||tool.function.arguments.length>4096)
          throw new Error('Local model tool invalid');
        blocks.push({type:'tool-call',id:tool.id,name:tool.function.name,arguments:tool.function.arguments});
      }
    }
    if(!blocks.length)throw new Error('Local model produced no answer');
    if(!['stop','tool_calls'].includes(choice.finish_reason))throw new Error('Local model answer incomplete');
    for(const [index,block] of blocks.entries()){
      signal.throwIfAborted();yield {type:'block-start',index,blockType:block.type};
      if(block.type==='text')yield {type:'text-delta',index,text:block.text};
      else yield {type:'tool-call-delta',index,id:block.id,name:block.name,argumentsDelta:block.arguments};
      yield {type:'block-end',index,block};
    }
    yield {type:'finish',reason:{kind:blocks.some(block=>block.type==='tool-call')?'tool-calls':'stop'}};
    }finally{deadline.dispose();}
  }
};}

export function cloudAdapterClass(LlmAdapter){
  const Protocol=localAdapterClass(LlmAdapter);
  return class SelectedCloudCaseModel extends Protocol {
    #token;#caseId;#source=null;
    constructor({origin,model,domain,caseId,token}){
      super({origin,model,domain});
      if(!['finance','legal','people','admin'].includes(domain)||
        !/^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/.test(caseId??'')||
        typeof token!=='string'||token.length<32||token.length>2048||/\s/.test(token))
        throw new Error('Explicit selected cloud session required');
      this.#token=token;this.#caseId=caseId;this.provider='selected-siliconflow';
    }
    setContext(value){
      if(!value||value.domain!==this.domain||value.case_id!==this.#caseId||
        !Number.isInteger(value.case_version)||value.case_version<1||
        !/^[a-f0-9]{64}$/.test(value.source_token??''))throw new Error('Fresh selected source required');
      this.#source={case_id:this.#caseId,case_version:value.case_version,source_token:value.source_token};
    }
    reset(){super.reset();this.#source=null;}
    async requestModel(raw,signal){
      if(!this.#source)throw new Error('Current selected source required');
      const value=JSON.parse(raw);
      const body=JSON.stringify({...this.#source,messages:value.messages,max_tokens:value.max_tokens});
      if(Buffer.byteLength(body)>512*1024||body.includes(this.#token))throw new Error('Protected or oversized context');
      return fetch(this.origin+'/api/harness-model/'+this.domain+'/chat',{
        method:'POST',redirect:'error',signal,headers:{'content-type':'application/json',
          accept:'application/json',authorization:'Bearer '+this.#token},body});
    }
  };
}
