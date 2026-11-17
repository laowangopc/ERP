import test from 'node:test';
import assert from 'node:assert/strict';
import { pathToFileURL } from 'node:url';
import path from 'node:path';
import fs from 'node:fs';
import os from 'node:os';
const file = path.resolve(import.meta.dirname, '../../../scripts/harness-finance-session.mjs');
const module = () => import(pathToFileURL(file));
const names = ['finance.list_pending_reviews', 'finance.get_receipt_summary', 'finance.propose_classification',
  'finance.explain_validation_errors', 'finance.preview_monthly_package', 'finance.search_policies', 'finance.get_budget_status'].sort();
const request = () => ({model:'Qwen/Qwen3.5-9B', stream:true, messages:[{role:'user',content:'synthetic prompt'}],
  tools:names.map(name=>({type:'function',function:{name,parameters:{type:'object',properties:{}}}}))});
const response = (patch={}) => Buffer.from(JSON.stringify({model:'Qwen/Qwen3.5-9B', object:'chat.completion',
  usage:{prompt_tokens:12,completion_tokens:3,total_tokens:15},
  choices:[{index:0,finish_reason:'stop',message:{role:'assistant',content:'synthetic answer'}}],...patch}));

test('FC-HFE-002 fixed upstream constraints', async()=>{
  const m=await module(), value=m.upstreamPayload(request(),'synthetic-id');
  assert.equal(m.LIMITS.requests,4); assert.equal(m.LIMITS.outputTokens,2048);
  assert.equal(m.LIMITS.httpMs,60000); assert.equal(m.LIMITS.sessionMs,300000);
  assert.equal(value.model,'Qwen/Qwen3.5-9B'); assert.equal(value.stream,false);
  assert.equal(value.enable_thinking,false); assert(!Object.hasOwn(value,'thinking'));
  assert(!Object.hasOwn(value,'request_id')); assert.equal(value.max_tokens,2048);
  assert.deepEqual(value.tools.map(x=>x.function.name).sort(),names.map(name=>name.replace('.','_')));
});
for(const mutation of ['model','tool','extra-tool','oversize','empty']) test('FC-HFE-002 reject request '+mutation,async()=>{
  const m=await module(), value=request();
  if(mutation==='model') value.model='paid-other';
  if(mutation==='tool') value.tools[0].function.name='shell';
  if(mutation==='extra-tool') value.tools.push(value.tools[0]);
  if(mutation==='oversize') value.messages[0].content='x'.repeat(65536);
  if(mutation==='empty') value.messages=[];
  assert.throws(()=>m.upstreamPayload(value,'id'));
});
for(const patch of [{model:'paid-other'},{object:'other'},{usage:null},
  {usage:{prompt_tokens:true,completion_tokens:3,total_tokens:4}},
  {usage:{prompt_tokens:12,completion_tokens:3,total_tokens:99}},
  {usage:{prompt_tokens:12,completion_tokens:2049,total_tokens:2061}}]) test('FC-HFE-003 malformed identity/usage '+JSON.stringify(patch),async()=>{
  const m=await module(); assert.throws(()=>m.validatedUsage(JSON.parse(response(patch))));
});
test('FC-HFE-003 valid actual token counters',async()=>{
  const m=await module(); assert.deepEqual(m.validatedUsage(JSON.parse(response())),{input_tokens:12,output_tokens:3,total_tokens:15});
});
test('FC-HFE-003 rejects invalid UTF-8 in a successful response',async()=>{
  const m=await module(),audit=[],body=response(),offset=body.indexOf('synthetic answer');
  assert(offset>=0);body[offset]=0xc3;body[offset+1]=0x28;
  const relay=new m.Relay({send:async()=>({status:200,body}),audit:event=>audit.push(event)});
  await assert.rejects(relay.dispatch(request()));
  assert.equal(relay.unknown,true);assert.equal(audit.at(-1).usage_status,'unknown');
});
for(const [label,mutate] of [
  ['model',text=>text.replace('{"model":','{"model":"paid-other","model":')],
  ['usage',text=>text.replace('"usage":{','"usage":{"prompt_tokens":1,"completion_tokens":1,"total_tokens":2},"usage":{')],
  ['choices',text=>text.replace('"choices":[','"choices":[],"choices":[')],
  ['nested message',text=>text.replace('"message":{"role":','"message":{"role":"user","role":')],
]) test('FC-HFE-003 rejects duplicate JSON key '+label,async()=>{
  const m=await module(),audit=[],body=Buffer.from(mutate(response().toString('utf8')));
  const relay=new m.Relay({send:async()=>({status:200,body}),audit:event=>audit.push(event)});
  await assert.rejects(relay.dispatch(request()));
  assert.equal(relay.unknown,true);assert.equal(audit.at(-1).usage_status,'unknown');
});
test('FC-HFE-003 forwards only validated usage counters',async()=>{
  const m=await module(),audit=[];
  const usage={prompt_tokens:12,completion_tokens:3,total_tokens:15,prompt_cache_hit_tokens:999999,
    prompt_tokens_details:{cached_tokens:999999,cache_write_tokens:'SECRET'},
    completion_tokens_details:{reasoning_tokens:999999},vendor:'SECRET'};
  const relay=new m.Relay({send:async()=>({status:200,body:response({usage})}),audit:event=>audit.push(event)});
  const answer=await relay.dispatch(request());
  assert.deepEqual(answer.usage,{prompt_tokens:12,completion_tokens:3,total_tokens:15});
  assert(!JSON.stringify(answer).includes('SECRET'));assert.equal(audit.at(-1).total_tokens,15);
});
test('FC-HFE-004 unknown forbids all subsequent dispatch',async()=>{
  const m=await module(); let calls=0; const audit=[];
  const relay=new m.Relay({send:async()=>{calls++;throw Error('SECRET endpoint body');},audit:event=>audit.push(event)});
  await assert.rejects(relay.dispatch(request()),error=>!error.message.includes('SECRET'));
  await assert.rejects(relay.dispatch(request()));
  assert.equal(calls,1); assert.equal(audit[0].usage_status,'unknown');
  assert.equal(audit.at(-1).usage_status,'unknown'); assert.equal(relay.unknown,true);
  assert(!JSON.stringify(audit).includes('synthetic prompt')); assert(!JSON.stringify(audit).includes('SECRET'));
});
test('FC-HFE-004 failed pending audit prevents network',async()=>{
  const m=await module(); let calls=0;
  const relay=new m.Relay({send:async()=>{calls++;},audit:()=>{throw Error('disk');}});
  await assert.rejects(relay.dispatch(request())); assert.equal(calls,0);
});

test('FC-HFE-004 short audit write with successful fsync prevents network',async(t)=>{
  const m=await module();let calls=0;
  const root=fs.mkdtempSync(path.join(os.tmpdir(),'finance-hfe-short-audit-'));
  const writer=m.auditWriter(path.join(root,'usage-audit.jsonl'));
  const original=fs.writeSync.bind(fs);
  t.mock.method(fs,'writeSync',(fd,data,...args)=>original(fd,Buffer.from(data).subarray(0,8)));
  const relay=new m.Relay({send:async()=>{calls++;return {status:200,body:response()};},audit:event=>writer.write(event)});
  try {await assert.rejects(relay.dispatch(request()));assert.equal(calls,0);}
  finally {writer.close();}
});
test('FC-HFE-004 failed settlement leaves unknown and no retry',async()=>{
  const m=await module(); let calls=0,audits=0;
  const relay=new m.Relay({send:async()=>{calls++;return {status:200,body:response()};},audit:()=>{if(++audits>1)throw Error('disk');}});
  await assert.rejects(relay.dispatch(request())); await assert.rejects(relay.dispatch(request()));
  assert.equal(calls,1); assert.equal(relay.unknown,true);
});
test('FC-HFE-005 four requests hard cap',async()=>{
  const m=await module(); let calls=0; const audit=[];
  const relay=new m.Relay({send:async()=>{calls++;return {status:200,body:response()};},audit:event=>audit.push(event)});
  for(let i=0;i<4;i++) assert.equal((await relay.dispatch(request())).choices[0].message.content,'synthetic answer');
  await assert.rejects(relay.dispatch(request())); assert.equal(calls,4);
  assert.equal(audit.filter(x=>x.usage_status==='known').length,4);
});
for(const status of [301,401,429,500]) test('FC-HFE-005 HTTP failure '+status,async()=>{
  const m=await module();let calls=0;const audit=[];
  const relay=new m.Relay({send:async()=>{calls++;return {status,body:Buffer.from('SECRET')};},audit:e=>audit.push(e)});
  await assert.rejects(relay.dispatch(request())); await assert.rejects(relay.dispatch(request()));
  assert.equal(calls,1);assert.equal(relay.unknown,true);assert(!JSON.stringify(audit).includes('SECRET'));
});
test('FC-HFE-009 HTTP 429 keeps only safe provider diagnosis',async()=>{
  const m=await module(),audit=[];
  const relay=new m.Relay({send:async()=>({status:429,retryAfter:'30',
    body:Buffer.from(JSON.stringify({code:20001,message:'SECRET vendor detail',other:'SECRET'}))}),audit:e=>audit.push(e)});
  await assert.rejects(relay.dispatch(request()));
  assert.deepEqual(audit.at(-1),{
    type:'request_failed',request_id:audit.at(-1).request_id,sequence:1,http_status:429,
    business_code:'20001',retry_after_seconds:30,usage_status:'unknown'});
  assert(!JSON.stringify(audit).includes('SECRET'));
});
for(const [label,body,retryAfter] of [
  ['nested code',Buffer.from('{"error":{"code":20001,"message":"SECRET"}}'),'5'],
  ['duplicate code',Buffer.from('{"code":20001,"code":20002}'),'5'],
  ['escaped duplicate after',Buffer.from('{"code":20001,"co\\u0064e":20002}'),'5'],
  ['escaped duplicate before',Buffer.from('{"co\\u0064e":20001,"code":20002}'),'5'],
  ['float code',Buffer.from('{"code":20001.0}'),'5'],
  ['exponent code',Buffer.from('{"code":2.0001e4}'),'5'],
  ['string code',Buffer.from('{"code":"20001","message":"SECRET"}'),'5'],
  ['negative code',Buffer.from('{"code":-1,"message":"SECRET"}'),'5'],
  ['invalid utf8',Buffer.from([0xc3,0x28]),'5'],
  ['oversize',Buffer.alloc(16385,0x31),'5'],
  ['invalid retry',Buffer.from('{"code":20001,"message":"SECRET"}'),'3601'],
]) test('FC-HFE-009 rejects unsafe diagnosis '+label,async()=>{
  const m=await module(),audit=[];
  const relay=new m.Relay({send:async()=>({status:429,body,retryAfter}),audit:e=>audit.push(e)});
  await assert.rejects(relay.dispatch(request()));
  const failed=audit.at(-1);assert.equal(failed.http_status,429);assert.equal(failed.usage_status,'unknown');
  if(label==='invalid retry'){
    assert.equal(failed.business_code,'20001');assert(!Object.hasOwn(failed,'category'));
    assert(!Object.hasOwn(failed,'retry_after_seconds'));
  }else{
    assert(!Object.hasOwn(failed,'business_code'));assert(!Object.hasOwn(failed,'category'));
    assert.equal(failed.retry_after_seconds,5);
  }
  assert(!JSON.stringify(audit).includes('SECRET'));
});
test('FC-HFE-009 unknown code is kept without a guessed category',async()=>{
  const m=await module(),audit=[];
  const relay=new m.Relay({send:async()=>({status:429,body:Buffer.from('{"code":987654321,"message":"SECRET"}')}),audit:e=>audit.push(e)});
  await assert.rejects(relay.dispatch(request()));
  assert.equal(audit.at(-1).business_code,'987654321');assert(!Object.hasOwn(audit.at(-1),'category'));
  assert(!JSON.stringify(audit).includes('SECRET'));
});
test('FC-HFE-009 non-429 never records provider diagnosis',async()=>{
  const m=await module(),audit=[];
  const relay=new m.Relay({send:async()=>({status:500,retryAfter:'30',
    body:Buffer.from('{"code":20001,"message":"SECRET"}')}),audit:e=>audit.push(e)});
  await assert.rejects(relay.dispatch(request()));
  assert.equal(audit.at(-1).http_status,500);assert(!Object.hasOwn(audit.at(-1),'business_code'));
  assert(!Object.hasOwn(audit.at(-1),'retry_after_seconds'));assert(!JSON.stringify(audit).includes('SECRET'));
});
test('FC-HFE-005 malformed content preserves known tokens but stops',async()=>{
  const m=await module();const audit=[];
  const relay=new m.Relay({send:async()=>({status:200,body:response({choices:[]})}),audit:e=>audit.push(e)});
  await assert.rejects(relay.dispatch(request()));await assert.rejects(relay.dispatch(request()));
  assert.equal(audit.at(-1).usage_status,'known');assert.equal(audit.at(-1).input_tokens,12);
});
test('FC-HFE-005 response cap fails unknown',async()=>{
  const m=await module();const relay=new m.Relay({send:async()=>({status:200,body:Buffer.alloc(1048577)}),audit:()=>{}});
  await assert.rejects(relay.dispatch(request()));assert.equal(relay.unknown,true);
});
test('FC-HFE-005 concurrent dispatch is never sent twice',async()=>{
  const m=await module();let finish,calls=0;
  const relay=new m.Relay({send:()=>{calls++;return new Promise(resolve=>finish=resolve);},audit:()=>{}});
  const first=relay.dispatch(request());await assert.rejects(relay.dispatch(request()));
  finish({status:200,body:response()});await first;assert.equal(calls,1);
});
test('FC-HFE-008 cancellation while upstream is pending remains unknown',async()=>{
  const m=await module();let finish;const audit=[];
  const relay=new m.Relay({send:()=>new Promise(resolve=>finish=resolve),audit:e=>audit.push(e)});
  const pending=relay.dispatch(request());relay.cancel();finish({status:200,body:response()});
  await assert.rejects(pending);await relay.settled;
  assert.equal(relay.unknown,true);assert.equal(audit.at(-1).usage_status,'unknown');
  await assert.rejects(relay.dispatch(request()));
});

for(const mutation of ['none','unknown-id','wrong-name','wrong-arguments','duplicate-result','unknown-result','wrong-result-name'])
test('FC-HFE-006 exact bidirectional tool alias and ID history '+mutation,async()=>{
  const m=await module();let calls=0;const sent=[];
  const wire={id:'owned_call_1',type:'function',function:{name:'finance_get_budget_status',arguments:'{}'}};
  const relay=new m.Relay({send:async payload=>{sent.push(payload);calls++;return {status:200,body:calls===1?
    response({choices:[{index:0,finish_reason:'tool_calls',message:{role:'assistant',content:null,tool_calls:[wire]}}]}):response()};},audit:()=>{}});
  const first=await relay.dispatch(request());
  assert.equal(first.choices[0].message.tool_calls[0].function.name,'finance.get_budget_status');
  assert.equal(first.choices[0].message.tool_calls[0].id,'owned_call_1');
  const next=request();next.messages.push(first.choices[0].message,
    {role:'tool',tool_call_id:'owned_call_1',name:'finance.get_budget_status',content:'{"synthetic":true}'});
  if(mutation==='unknown-id')next.messages[1].tool_calls[0].id='unissued';
  if(mutation==='wrong-name')next.messages[1].tool_calls[0].function.name='finance.search_policies';
  if(mutation==='wrong-arguments')next.messages[1].tool_calls[0].function.arguments='{"altered":true}';
  if(mutation==='duplicate-result')next.messages.push(next.messages[2]);
  if(mutation==='unknown-result')next.messages[2].tool_call_id='unissued';
  if(mutation==='wrong-result-name')next.messages[2].name='finance.search_policies';
  if(mutation==='none'){
    await relay.dispatch(next);assert.equal(calls,2);
    assert.equal(sent[1].messages[1].tool_calls[0].function.name,'finance_get_budget_status');
    assert.equal(sent[1].messages[2].name,'finance_get_budget_status');
    assert.equal(sent[1].messages[2].tool_call_id,'owned_call_1');
  }else{await assert.rejects(relay.dispatch(next));assert.equal(calls,1);}
});
