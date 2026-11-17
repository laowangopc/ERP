/** Private single-turn rc.7 controller. No shared home, retry, resume or core budget write. */
import fs from 'node:fs';
import fsp from 'node:fs/promises';
import path from 'node:path';
import http from 'node:http';
import https from 'node:https';
import {spawn} from 'node:child_process';
import {createHash,randomUUID,timingSafeEqual} from 'node:crypto';
import {pathToFileURL,fileURLToPath} from 'node:url';
import {TextDecoder} from 'node:util';

export const LIMITS=Object.freeze({requests:4,outputTokens:2048,inputTokens:200000,httpMs:60000,
  sessionMs:300000,requestBytes:65536,responseBytes:1048576});
export const MODEL='Qwen/Qwen3.5-9B';
export const PROVIDER='finance-siliconflow-loopback';
export const TOOLS=['finance.list_pending_reviews','finance.get_receipt_summary','finance.propose_classification',
  'finance.explain_validation_errors','finance.preview_monthly_package','finance.search_policies','finance.get_budget_status'].sort();
const aliases=new Map(TOOLS.map(name=>[name,name.replace('.','_')]));
const nativeNames=new Map([...aliases].map(([name,alias])=>[alias,name]));
const endpoint='https://api.siliconflow.com/v1/chat/completions';
const project=path.resolve(import.meta.dirname,'..');
const digest=value=>createHash('sha256').update(value).digest('hex');
const fail=()=>new Error('finance session request refused');
const plain=x=>x!==null&&typeof x==='object'&&!Array.isArray(x);
const canonical=x=>JSON.stringify(x,(_key,value)=>plain(value)?Object.fromEntries(Object.entries(value).sort(([a],[b])=>a.localeCompare(b))):value);
const integer=x=>Number.isSafeInteger(x)&&x>=0;

function strictJson(body){
  if(!Buffer.isBuffer(body))throw fail();
  let text;try{text=new TextDecoder('utf-8',{fatal:true}).decode(body);}catch{throw fail();}
  let index=0;
  const whitespace=()=>{while(index<text.length&&/[\u0009\u000a\u000d\u0020]/.test(text[index]))index++;};
  const string=()=>{
    if(text[index]!=='"')throw fail();const start=index++;
    while(index<text.length){
      const code=text.charCodeAt(index);
      if(text[index]==='"'){index++;try{return JSON.parse(text.slice(start,index));}catch{throw fail();}}
      if(text[index]==='\\'){
        index++;if(index>=text.length)throw fail();
        if(text[index]==='u'){
          if(!/^[0-9a-fA-F]{4}$/.test(text.slice(index+1,index+5)))throw fail();index+=5;continue;
        }
        if(!'"\\/bfnrt'.includes(text[index]))throw fail();index++;continue;
      }
      if(code<=0x1f)throw fail();index++;
    }
    throw fail();
  };
  const value=()=>{
    whitespace();const token=text[index];
    if(token==='"'){string();return;}
    if(token==='{'){
      index++;whitespace();const keys=new Set();if(text[index]==='}'){index++;return;}
      while(true){
        whitespace();const key=string();if(keys.has(key))throw fail();keys.add(key);whitespace();
        if(text[index++]!==':')throw fail();value();whitespace();
        if(text[index]==='}'){index++;return;}if(text[index++]!==',')throw fail();
      }
    }
    if(token==='['){
      index++;whitespace();if(text[index]===']'){index++;return;}
      while(true){value();whitespace();if(text[index]===']'){index++;return;}if(text[index++]!==',')throw fail();}
    }
    for(const literal of ['true','false','null'])if(text.startsWith(literal,index)){index+=literal.length;return;}
    const number=/^-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?/.exec(text.slice(index));
    if(!number)throw fail();index+=number[0].length;
  };
  value();whitespace();if(index!==text.length)throw fail();
  try{return JSON.parse(text);}catch{throw fail();}
}

export function upstreamPayload(value,_requestId){
  if(!plain(value)||value.model!==MODEL||!Array.isArray(value.messages)||!value.messages.length||value.messages.length>64
    ||!Array.isArray(value.tools)||value.tools.length!==TOOLS.length)throw fail();
  if(JSON.stringify(value).length>LIMITS.requestBytes||Buffer.byteLength(JSON.stringify(value))>LIMITS.requestBytes)throw fail();
  const names=value.tools.map(tool=>tool?.type==='function'?tool.function?.name:undefined).sort();
  if(canonical(names)!==canonical(TOOLS))throw fail();
  const tools=value.tools.map(tool=>({type:'function',function:{...tool.function,name:aliases.get(tool.function.name)}}));
  const messages=value.messages.map(message=>{
    if(!plain(message)||!['system','user','assistant','tool'].includes(message.role))throw fail();
    const result={...message};
    if(message.role==='tool'&&message.name!==undefined){
      if(!aliases.has(message.name))throw fail();result.name=aliases.get(message.name);
    }
    if(message.tool_calls!==undefined){
      if(message.role!=='assistant'||!Array.isArray(message.tool_calls))throw fail();
      result.tool_calls=message.tool_calls.map(call=>{
        if(!aliases.has(call?.function?.name))throw fail();
        return {...call,function:{...call.function,name:aliases.get(call.function.name)}};
      });
    }
    return result;
  });
  const payload={model:MODEL,messages,tools,tool_choice:'auto',stream:false,enable_thinking:false,
    max_tokens:LIMITS.outputTokens,temperature:0};
  if(Buffer.byteLength(JSON.stringify(payload))>LIMITS.requestBytes)throw fail();
  return payload;
}

export function validatedUsage(value){
  if(!plain(value)||value.model!==MODEL||(value.object!==undefined&&value.object!=='chat.completion')||!plain(value.usage))throw fail();
  const {prompt_tokens:a,completion_tokens:b,total_tokens:c}=value.usage;
  if(![a,b,c].every(integer)||a>LIMITS.inputTokens||b>LIMITS.outputTokens||a+b!==c)throw fail();
  return {input_tokens:a,output_tokens:b,total_tokens:c};
}

function decodedKeyCount(text,target){
  const pattern=/"(?:\\["\\/bfnrt]|\\u[0-9a-fA-F]{4}|[^"\\\u0000-\u001f])*"\s*:/g;
  let count=0;
  for(const match of text.matchAll(pattern)){
    const raw=match[0].slice(0,match[0].lastIndexOf(':')).trimEnd();
    let key;try{key=JSON.parse(raw);}catch{return -1;}
    if(key===target)count++;
  }
  return count;
}

export function safeFailureMetadata(status,body,retryAfter){
  const result={};
  if(status!==429)return result;
  if(typeof retryAfter==='string'&&/^(0|[1-9][0-9]{0,3})$/.test(retryAfter)){
    const seconds=Number(retryAfter);if(seconds<=3600)result.retry_after_seconds=seconds;
  }
  if(!Buffer.isBuffer(body)||body.length===0||body.length>16384)return result;
  const text=body.toString('utf8');
  if(!Buffer.from(text,'utf8').equals(body)||decodedKeyCount(text,'code')!==1)return result;
  let value;try{value=JSON.parse(text);}catch{return result;}
  if(!plain(value)||!Object.hasOwn(value,'code'))return result;
  const tokens=[...text.matchAll(/"code"\s*:\s*(-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?|true|false|null|"(?:\\["\\/bfnrt]|\\u[0-9a-fA-F]{4}|[^"\\\u0000-\u001f])*")/g)];
  if(tokens.length!==1)return result;
  const raw=value.code,token=tokens[0][1];
  if(!Number.isSafeInteger(raw)||raw<0||raw>999999999||token!==String(raw))return result;
  result.business_code=String(raw);
  return result;
}

function validateAnswer(value,issued){
  if(!Array.isArray(value.choices)||value.choices.length!==1)throw fail();
  const choice=value.choices[0],message=choice?.message;
  if(choice.index!==0||!plain(message)||message.role!=='assistant'||message.function_call!=null||message.refusal!=null)throw fail();
  if(choice.finish_reason==='stop'){
    if(message.tool_calls!=null||typeof message.content!=='string'||!message.content.trim()||Buffer.byteLength(message.content)>65536)throw fail();
    return {...value,choices:[{index:0,finish_reason:'stop',message:{role:'assistant',content:message.content}}]};
  }
  if(choice.finish_reason!=='tool_calls'||!Array.isArray(message.tool_calls)||message.tool_calls.length!==1)throw fail();
  const call=message.tool_calls[0],name=nativeNames.get(call?.function?.name);
  if(!name||call.type!=='function'||typeof call.id!=='string'||!/^[A-Za-z0-9_-]{1,128}$/.test(call.id)||issued.has(call.id)
    ||typeof call.function.arguments!=='string'||Buffer.byteLength(call.function.arguments)>16384)throw fail();
  const args=JSON.parse(call.function.arguments);if(!plain(args))throw fail();
  issued.set(call.id,{name,args:canonical(args)});
  return {...value,choices:[{index:0,finish_reason:'tool_calls',message:{role:'assistant',content:typeof message.content==='string'?message.content:null,
    tool_calls:[{id:call.id,type:'function',function:{name,arguments:call.function.arguments}}]}}]};
}

export class Relay{
  constructor({send,audit}){this.send=send;this.audit=audit;this.count=0;this.unknown=false;this.stopped=false;this.busy=false;
    this.issued=new Map();this.results=new Map();this.base=null;this.settled=Promise.resolve();this.cancelled=false;}
  cancel(){this.stopped=true;this.cancelled=true;if(this.busy)this.unknown=true;}
  history(messages){
    const base=messages.filter(x=>x.role==='system'||x.role==='user');
    if(this.base===null){if(messages.some(x=>x.role==='assistant'||x.role==='tool'))throw fail();this.base=canonical(base);}
    else if(canonical(base)!==this.base)throw fail();
    const calls=new Set(),results=new Set();
    for(const message of messages){
      if(message.role==='assistant'){
        if(!Array.isArray(message.tool_calls)||message.tool_calls.length!==1)throw fail();
        const call=message.tool_calls[0],original=this.issued.get(call.id);
        if(!original||calls.has(call.id)||call.type!=='function'||call.function?.name!==original.name
          ||canonical(JSON.parse(call.function.arguments))!==original.args)throw fail();
        calls.add(call.id);
      }
      if(message.role==='tool'){
        const id=message.tool_call_id,original=this.issued.get(id);
        if(!original||!calls.has(id)||results.has(id)||(message.name!==undefined&&message.name!==original.name))throw fail();
        const hash=digest(canonical(message));
        if(this.results.has(id)&&this.results.get(id)!==hash)throw fail();
        this.results.set(id,hash);results.add(id);
      }
    }
    if(calls.size!==this.issued.size||results.size!==this.issued.size)throw fail();
  }
  async dispatch(value){
    if(this.stopped||this.busy||this.count>=LIMITS.requests)throw fail();
    this.busy=true;let pending=false,known=false,requestId=randomUUID(),status=null,diagnostic={},resolveSettled;
    this.settled=new Promise(resolve=>resolveSettled=resolve);
    try{
      const payload=upstreamPayload(value,requestId);this.history(value.messages);
      this.audit({type:'request_pending',request_id:requestId,sequence:this.count+1,usage_status:'unknown'});
      pending=true;this.count++;
      const returned=await this.send(payload,requestId);status=returned.status;
      diagnostic=safeFailureMetadata(status,returned.body,returned.retryAfter);
      if(this.cancelled)throw fail();
      if(status!==200||!Buffer.isBuffer(returned.body)||returned.body.length>LIMITS.responseBytes)throw fail();
      const answer=strictJson(returned.body),usage=validatedUsage(answer);
      this.audit({type:'request_finished',request_id:requestId,sequence:this.count,http_status:status,
        usage_status:'known',...usage});known=true;
      return {...validateAnswer(answer,this.issued),usage:{prompt_tokens:usage.input_tokens,
        completion_tokens:usage.output_tokens,total_tokens:usage.total_tokens}};
    }catch{
      this.stopped=true;
      if(pending&&!known){this.unknown=true;try{this.audit({type:'request_failed',request_id:requestId,sequence:this.count,
        http_status:integer(status)&&status>=100&&status<=599?status:null,...diagnostic,usage_status:'unknown'});}catch{}}
      throw fail();
    }finally{this.busy=false;resolveSettled();}
  }
}

function sendUpstream(secret,payload,requestId,signal){
  const body=Buffer.from(JSON.stringify(payload));
  return new Promise((resolve,reject)=>{
    const request=https.request(endpoint,{method:'POST',agent:false,signal,headers:{'Content-Type':'application/json',
      Authorization:`Bearer ${secret}`,'Content-Length':body.length,'X-Request-ID':requestId}},response=>{
      const chunks=[];let size=0;
      response.on('data',chunk=>{size+=chunk.length;if(size>LIMITS.responseBytes){response.destroy();request.destroy(fail());}else chunks.push(chunk);});
      response.on('end',()=>resolve({status:response.statusCode,body:Buffer.concat(chunks),
        retryAfter:typeof response.headers['retry-after']==='string'?response.headers['retry-after']:undefined}));
      response.on('error',()=>reject(fail()));
      response.on('aborted',()=>reject(fail()));
    });
    const timer=setTimeout(()=>request.destroy(fail()),LIMITS.httpMs);
    request.on('close',()=>clearTimeout(timer));request.on('error',()=>reject(fail()));
    request.end(body);
  });
}

export function auditWriter(filename){
  const fd=fs.openSync(filename,'wx',0o600),identity=fs.fstatSync(fd);let sequence=0;
  return {write(event){const current=fs.lstatSync(filename);if(current.isSymbolicLink()||current.dev!==identity.dev||current.ino!==identity.ino||current.nlink!==1)throw fail();
    const record=Buffer.from(JSON.stringify({schema:'finance-harness-usage/v1',event_sequence:++sequence,at:new Date().toISOString(),...event})+'\n');
    if(fs.writeSync(fd,record)!==record.length)throw fail();fs.fsyncSync(fd);},
    close(){fs.closeSync(fd);}};
}

function cleanEnvironment(){
  const env={};for(const name of ['SystemRoot','WINDIR','COMSPEC','PATH','PATHEXT','TEMP','TMP'])if(process.env[name])env[name]=process.env[name];
  return {...env,DSH_TELEMETRY_DISABLED:'1',DSH_TELEMETRY_MODE:'disabled',DSH_PERMISSION_MODE:'read-only',NO_PROXY:'127.0.0.1',WZ_FINANCE_LIVE_CLOUD:'0'};
}

function kernelGuard(ports){return `import net from 'node:net';import dns from 'node:dns';import {syncBuiltinESMExports} from 'node:module';
const allowed=new Set(${JSON.stringify(ports)}),connect=net.Socket.prototype.connect;
net.Socket.prototype.connect=function(...args){if(Array.isArray(args[0]))args=args[0];const o=typeof args[0]==='object'?args[0]:{port:args[0],host:args[1]};
if(o.host!=='127.0.0.1'||!allowed.has(Number(o.port))||o.path)throw Error('finance network denied');return connect.apply(this,args);};
const lookup=dns.lookup;dns.lookup=function(host,...args){if(host!=='127.0.0.1')throw Error('finance DNS denied');return lookup.call(this,host,...args);};syncBuiltinESMExports();`;}

const PINS={
  'package-lock.json':'0ba0017e354d015898a9025290c5c0bbbc04d672c1b0f85d0c5b7958f613cfa8',
  'node_modules/@deepseek-ai/dsh/lib/bin.js':'c0226687bb20f45c603ec6fe50f3de16d1c3510c3a803304ec575ef9bc366c62',
  'node_modules/@deepseek-ai/dsh-base/cordis.patch.yml':'9870a518274194c0e1ebd870cee2737fbc2ffc04ae36887871ffe6fcf74beac1',
  'node_modules/@deepseek-ai/dsh-headless/cordis.patch.yml':'534dc49c84b0fb9c2d3278dc8990f577d57b7a88442941444b58c96ac1a09ba0'};
const PLUGIN_PINS={'package.json':'df9c247bc0f4312b7759eb1768ea450efafc8040cb5cd26c1d2844cc71133328',
  'lib/index.js':'95c71d4318a8085b014ae1d6cf2f8edc95e30d92b4ebf139b4c1672c6e286089',
  'lib/index.d.ts':'eaf0dd8e7503a903fd4621abc807ab8978f622042ffe7fd4fc8fa525d574336b'};

async function trustedFile(filename,expected){
  const stat=await fsp.lstat(filename);if(!stat.isFile()||stat.isSymbolicLink()||stat.nlink!==1)throw fail();
  const body=await fsp.readFile(filename);if(expected&&digest(body)!==expected)throw fail();return body;
}

export async function runSession(input,{send}={}){
  if(!plain(input)||Object.keys(input).sort().join(',')!=='corePort,harnessRoot,harnessToken,prompt,schema,siliconflowKey'
    ||input.schema!=='finance-harness-session/v1'||typeof input.prompt!=='string'||!input.prompt.trim()
    ||[...input.prompt].length>4096||Buffer.byteLength(input.prompt)>16384||input.prompt.includes('\0')
    ||!Number.isInteger(input.corePort)||input.corePort<1||input.corePort>65535)throw fail();
  for(const key of ['harnessToken','siliconflowKey'])if(typeof input[key]!=='string'||!input[key]||input[key].length>8192||/[\x00-\x20\x7f]/.test(input[key]))throw fail();
  const harness=path.resolve(input.harnessRoot),modules=path.join(harness,'node_modules');
  if(await fsp.realpath(harness)!==harness)throw fail();
  for(const [name,hash]of Object.entries(PINS))await trustedFile(path.join(harness,name),hash);
  if(JSON.parse(await trustedFile(path.join(modules,'@deepseek-ai/dsh/package.json'))).version!=='0.1.0-rc.7')throw fail();
  const runtimeParent=path.join(project,'.runtime');await fsp.mkdir(runtimeParent,{recursive:true});
  if(await fsp.realpath(runtimeParent)!==runtimeParent||(await fsp.lstat(runtimeParent)).isSymbolicLink())throw fail();
  const runRoot=await fsp.mkdtemp(path.join(runtimeParent,'finance-session-'));
  const home=path.join(runRoot,'home'),workspace=path.join(runRoot,'workspace'),agentsHome=path.join(runRoot,'agents-home');
  for(const directory of [home,workspace,agentsHome])await fsp.mkdir(directory);
  const audit=auditWriter(path.join(runRoot,'usage-audit.jsonl'));
  let kernel,server,relay,ended,control=null,timedOut=false,exitCode=null;
  const relayToken=randomUUID()+randomUUID(),upstreamAbort=new AbortController();
  try{
    audit.write({type:'session_start',session_id:path.basename(runRoot),provider:PROVIDER,model:MODEL,limits:LIMITS,prompt_sha256:digest(input.prompt),usage_status:'not_dispatched'});
    relay=new Relay({send:send??((payload,requestId)=>sendUpstream(input.siliconflowKey,payload,requestId,upstreamAbort.signal)),audit:event=>audit.write(event)});
    server=http.createServer(async(request,response)=>{
      const safeError=()=>{if(!response.headersSent)response.writeHead(503,{'Content-Type':'application/json','Cache-Control':'no-store'});response.end('{"error":{"message":"finance request stopped"}}');};
      try{
        const auth=request.headers.authorization??'',expected=`Bearer ${relayToken}`;
        if(request.method!=='POST'||request.url!=='/v1/chat/completions'||request.headers.host!==`127.0.0.1:${server.address().port}`
          ||auth.length!==expected.length||!timingSafeEqual(Buffer.from(auth),Buffer.from(expected)))throw fail();
        const chunks=[];let size=0;for await(const chunk of request){size+=chunk.length;if(size>LIMITS.requestBytes)throw fail();chunks.push(chunk);}
        const answer=await relay.dispatch(JSON.parse(Buffer.concat(chunks).toString('utf8')));
        response.writeHead(200,{'Content-Type':'text/event-stream','Cache-Control':'no-store'});
        const choice=answer.choices[0],delta={...choice.message};delete delta.role;
        if(delta.tool_calls)delta.tool_calls=delta.tool_calls.map((call,index)=>({index,...call}));
        const common={id:'hfe-'+randomUUID(),created:0,object:'chat.completion.chunk',model:MODEL};
        response.write('data: '+JSON.stringify({...common,choices:[{index:0,delta:{role:'assistant',...delta},finish_reason:null}]})+'\n\n');
        response.write('data: '+JSON.stringify({...common,choices:[{index:0,delta:{},finish_reason:choice.finish_reason}],usage:answer.usage})+'\n\n');
        response.end('data: [DONE]\n\n');
      }catch{safeError();}
    });
    server.headersTimeout=10000;server.requestTimeout=70000;
    await new Promise((resolve,reject)=>{server.once('error',reject);server.listen(0,'127.0.0.1',resolve);});
    const profile=path.join(home,'profiles/finance-session'),driverRoot=path.join(profile,'node_modules/@weizhi/finance-session-driver');
    const pluginRoot=path.join(profile,'node_modules/@weizhi/finance-tools'),presetRoot=path.join(home,'.agent-presets/finance');
    await fsp.mkdir(driverRoot,{recursive:true});await fsp.mkdir(path.join(pluginRoot,'lib'),{recursive:true});await fsp.mkdir(presetRoot,{recursive:true});
    for(const[name,hash]of Object.entries(PLUGIN_PINS))await fsp.writeFile(path.join(pluginRoot,name),await trustedFile(path.join(project,'harness-profile/finance-tools',name),hash),{flag:'wx'});
    const preset=await trustedFile(path.join(project,'harness-profile/agent-preset/finance/agent.cordis.yml'),'c47f45585d17a3006be225f889d13560aff3bc37c23cb8bbf3a00270984a8431');
    await fsp.writeFile(path.join(presetRoot,'agent.cordis.yml'),preset.toString().replace("name: '@weizhi/finance-tools'","name: '@weizhi/finance-tools'\n  config:\n    coreBaseURL: "+JSON.stringify(`http://127.0.0.1:${input.corePort}`)),{flag:'wx'});
    await fsp.writeFile(path.join(driverRoot,'index.mjs'),await trustedFile(path.join(project,'scripts/harness-finance-kernel-driver.mjs')),{flag:'wx'});
    await fsp.writeFile(path.join(driverRoot,'package.json'),JSON.stringify({name:'@weizhi/finance-session-driver',type:'module',main:'index.mjs'}),{flag:'wx'});
    await fsp.writeFile(path.join(profile,'package.json'),JSON.stringify({name:'finance-session',private:true,type:'module',dsh:{profile:{bundles:['@deepseek-ai/dsh-base','@deepseek-ai/dsh-headless']}}}),{flag:'wx'});
    const base=(await trustedFile(path.join(modules,'@deepseek-ai/dsh-base/cordis.patch.yml'))).toString();
    const disabled=new Set([...base.matchAll(/^\s*- id: (tool-[\w-]+)\s*$/gm)].map(match=>match[1]));
    for(const id of ['llm-deepseek','llm-retry','session-title-llm','agent-instructions','skill-filesystem','web','web-search-deepseek',
      'code-runtime','goal-round-driver','compaction-basic','command-compact','plan-mode','headless-runner'])disabled.add(id);
    const patches=[...disabled].map(id=>({id,disabled:true}));
    patches.push({id:'tools',config:{mode:'native'}},{id:'system-prompt',config:{persona:''}},
      {id:'agent-default-model',config:{provider:PROVIDER,model:MODEL}},
      {id:'llm-pi-ai',config:{providers:{[PROVIDER]:{api:'openai-completions',apiKeyEnv:'WZ_FINANCE_RELAY_TOKEN',
        baseURL:`http://127.0.0.1:${server.address().port}/v1`,timeoutMs:65000,streamIdleTimeoutMs:65000,
        retryPolicy:{mode:'normal',maxRetries:0},models:[{id:MODEL,contextWindow:LIMITS.inputTokens,maxTokens:LIMITS.outputTokens}]}}}},
      {insert:[{id:'agent-presets',name:'@deepseek-ai/dsh-agent-presets',config:{default:'finance',roots:[],includeUserRoot:true}},
        {id:'finance-session-runner',name:'@weizhi/finance-session-driver'}]});
    await fsp.writeFile(path.join(profile,'cordis.patch.yml'),JSON.stringify(patches),{flag:'wx'});
    const guard=path.join(runRoot,'network-guard.mjs');await fsp.writeFile(guard,kernelGuard([input.corePort,server.address().port]),{flag:'wx'});
    await fsp.writeFile(path.join(runRoot,'provenance.json'),JSON.stringify({provider:PROVIDER,model:MODEL,runtime_version:'0.1.0-rc.7',runtime_pins:PINS,plugin_pins:PLUGIN_PINS,
      tools:TOOLS,disabled:[...disabled],core_port:input.corePort}),{flag:'wx'});
    kernel=spawn(process.execPath,['--import',pathToFileURL(guard).href,path.join(modules,'@deepseek-ai/dsh/lib/bin.js'),
      '--profile','finance-session','single private finance request'],{cwd:workspace,windowsHide:true,
      env:{...cleanEnvironment(),DSH_HOME:home,DSH_AGENTS_HOME:agentsHome,WZ_FINANCE_HARNESS_TOKEN:input.harnessToken,
        WZ_FINANCE_RELAY_TOKEN:relayToken,WZ_FINANCE_SESSION_ROOT:runRoot},stdio:['pipe','pipe','pipe','pipe']});
    let logBytes=0,controlBytes=0;const controlChunks=[];
    for(const stream of [kernel.stdout,kernel.stderr])stream.on('data',chunk=>{logBytes+=chunk.length;if(logBytes>1048576)kernel.kill();});
    kernel.stdio[3].on('data',chunk=>{controlBytes+=chunk.length;if(controlBytes>131072)kernel.kill();else controlChunks.push(chunk);});
    ended=new Promise((resolve,reject)=>{kernel.once('error',reject);kernel.once('close',code=>resolve(code));});
    kernel.stdin.on('error',()=>{});kernel.stdin.end(JSON.stringify({prompt:input.prompt}));
    const timer=setTimeout(()=>{timedOut=true;relay.stopped=true;kernel.kill();},LIMITS.sessionMs);
    try{exitCode=await ended;}finally{clearTimeout(timer);}
    try{control=JSON.parse(Buffer.concat(controlChunks).toString('utf8'));}catch{}
    for(const[name,hash]of Object.entries(PINS))await trustedFile(path.join(harness,name),hash);
  }catch{exitCode=1;}finally{
    if(relay){if(relay.busy)relay.cancel();else relay.stopped=true;}
    upstreamAbort.abort();
    if(kernel&&kernel.exitCode===null&&kernel.signalCode===null){kernel.kill();if(ended)await ended.catch(()=>{});}
    if(server){server.closeAllConnections();await new Promise(resolve=>server.close(resolve));}
    if(relay)await relay.settled;
  }
  const success=exitCode===0&&!timedOut&&!relay?.unknown&&control?.status==='completed'&&control?.durable_verified===true
    &&typeof control.text==='string'&&Buffer.byteLength(control.text)<=65536;
  const result={code:success?0:1,runRoot,owned_process_stopped:!kernel||kernel.exitCode!==null||kernel.signalCode!==null,
    model_requests:relay?.count??0,usage_status:relay?.unknown?'unknown':(relay?.count?'known':'not_dispatched')};
  try{audit.write({type:'session_end',status:success?'completed':'failed',usage_status:result.usage_status,model_requests:result.model_requests});}
  catch{result.code=1;result.usage_status='unknown';}finally{audit.close();}
  if(result.code===0)Object.assign(result,{answer:control.text,session_id:control.session_id,tool_calls:control.tool_calls,durable_verified:true});
  return result;
}

async function main(){
  try{const chunks=[];let size=0;for await(const chunk of process.stdin){size+=chunk.length;if(size>65536)throw fail();chunks.push(chunk);}
    const result=await runSession(JSON.parse(Buffer.concat(chunks).toString('utf8')));
    process.stderr.write(`会话审计：${path.join(result.runRoot,'usage-audit.jsonl')}\n`);
    if(result.code===0)process.stdout.write(result.answer+'\n');
    else process.stderr.write('会话未完成；请核对审计中的已知用量与 unknown，不要把未知用量视为零。\n');
    process.exitCode=result.code;
  }catch{process.stderr.write('会话入口校验失败，未取得可用答复。\n');process.exitCode=1;}
}
if(process.argv[1]&&path.resolve(process.argv[1])===fileURLToPath(import.meta.url))await main();
