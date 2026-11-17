const DOMAINS=new Set(['finance','legal','people','admin']);
const OPERATIONS=new Set(['context','guidance','plan']);
const FOCUSES=new Set(['next','missing','blockers','progress']);
const HEX=/^[a-f0-9]{64}$/;
const UUID=/^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/;

function exactObject(value,keys){
  if(!value||typeof value!=='object'||Array.isArray(value)||
    ![Object.prototype,null].includes(Object.getPrototypeOf(value)))throw new Error('Invalid scoped object');
  if(Object.keys(value).length!==keys.length||keys.some(key=>!Object.hasOwn(value,key)))throw new Error('Invalid scoped fields');
}

function validateResult(value,domain,caseId,view,synthetic){
  exactObject(value,['format','domain','case_id','case_version','case_status','source_token','synthetic','mutated',
    'requires_human_confirmation','view','missing_fields','steps','evidence','answer',
    ...(Object.hasOwn(value,'incident_check')?['incident_check']:[])]);
  if(value.format!=='function-harness-case-guide/1'||value.domain!==domain||value.case_id!==caseId||
     !Number.isInteger(value.case_version)||value.case_version<1||!HEX.test(value.source_token)||
     value.synthetic!==synthetic||value.mutated!==false||value.requires_human_confirmation!==true||value.view!==view||
     !['active','paused','completed','cancelled'].includes(value.case_status)||
     typeof value.answer!=='string'||value.answer.length>8000)throw new Error('Invalid scoped result');
  if(!Array.isArray(value.missing_fields)||value.missing_fields.length>100||!Array.isArray(value.steps)||value.steps.length>100||
     !Array.isArray(value.evidence)||value.evidence.length>200)throw new Error('Invalid scoped collections');
  for(const field of value.missing_fields){
    exactObject(field,['key','label']);
    if(typeof field.key!=='string'||field.key.length>80||typeof field.label!=='string'||field.label.length>300)throw new Error('Invalid field');
  }
  for(const step of value.steps){
    exactObject(step,['key','title','status','ready','blockers']);
    if(typeof step.key!=='string'||step.key.length>80||typeof step.title!=='string'||step.title.length>300||
      !['pending','done','skipped'].includes(step.status)||typeof step.ready!=='boolean'||
      !Array.isArray(step.blockers)||step.blockers.length>100||step.blockers.some(item=>typeof item!=='string'||item.length>1000))
      throw new Error('Invalid step');
  }
  const incidents=new Map();
  if(Object.hasOwn(value,'incident_check')){
    const check=value.incident_check;
    exactObject(check,['total_count','unresolved_count','items','omitted_count','source_token']);
    if(!Number.isInteger(check.total_count)||check.total_count<1||
      !Number.isInteger(check.unresolved_count)||check.unresolved_count<0||check.unresolved_count>check.total_count||
      !Number.isInteger(check.omitted_count)||check.omitted_count<0||!HEX.test(check.source_token??'')||
      !Array.isArray(check.items)||check.items.length>20||check.items.length+check.omitted_count!==check.total_count)
      throw new Error('Invalid incident summary');
    for(const item of check.items){
      exactObject(item,['id','version','status','step','needs_resolution_review']);
      if(!UUID.test(item.id??'')||incidents.has(item.id)||!Number.isInteger(item.version)||item.version<1||
        !['open','retry_pending','human_takeover','resolved','needs_review'].includes(item.status)||
        item.step!==null&&!value.steps.some(step=>step.key===item.step)||
        typeof item.needs_resolution_review!=='boolean'||item.status==='resolved'&&item.needs_resolution_review)
        throw new Error('Invalid incident reference');
      incidents.set(item.id,item);
    }
    const unresolved=check.items.filter(item=>item.needs_resolution_review).length;
    if(unresolved>check.unresolved_count||check.omitted_count===0&&unresolved!==check.unresolved_count)
      throw new Error('Invalid incident counts');
  }
  for(const item of value.evidence){
    exactObject(item,['kind','id','key','version']);
    if(item.kind==='workflow_incident'){
      const incident=incidents.get(item.id);
      if(!incident||item.version!==incident.version||item.key!==(incident.step??''))throw new Error('Invalid incident evidence');
      continue;
    }
    if(!['workflow_case','workflow_step','workflow_material'].includes(item.kind)||item.id!==caseId||
      typeof item.key!=='string'||item.key.length>80||item.version!==value.case_version)throw new Error('Invalid source reference');
  }
  return value;
}

import {httpAbort} from './http-abort.mjs';

export class ScopedCaseClient {
  #origin;#domain;#caseId;#token;#fetch;#synthetic;
  constructor({origin,domain,caseId,token,synthetic,fetch:transport=globalThis.fetch}){
    const match=typeof origin==='string'&&origin.match(/^http:\/\/127\.0\.0\.1:(\d{2,5})$/);
    if(!match||Number(match[1])<1024||Number(match[1])>65535)throw new Error('Exact same-host origin required');
    if(!DOMAINS.has(domain)||!UUID.test(caseId??''))throw new Error('Explicit domain and selected case required');
    if(typeof token!=='string'||token.length<32||token.length>2048||/\s/.test(token))throw new Error('Scoped identity is unavailable');
    if(typeof transport!=='function')throw new Error('Scoped transport is unavailable');
    if(typeof synthetic!=='boolean')throw new Error('Explicit selected-case data mode required');
    this.#origin=origin;this.#domain=domain;this.#caseId=caseId;this.#token=token;this.#fetch=transport;this.#synthetic=synthetic;
  }
  get domain(){return this.#domain;}
  async request(operation,args,signal){
    if(!OPERATIONS.has(operation))throw new Error('Read-only operation required');
    const keys=operation==='context'?[]:operation==='guidance'?['source_token','focus']:['source_token'];
    // The installed defineTool parameter root is open; enforce the real boundary here.
    exactObject(args,keys);
    if(operation!=='context'&&!HEX.test(args.source_token??''))throw new Error('Current source token required');
    if(operation==='guidance'&&!FOCUSES.has(args.focus))throw new Error('Allowed case focus required');
    const view=operation==='guidance'?args.focus:operation;
    const deadline=httpAbort(signal,10000),combined=deadline.signal;
    try{
    if(combined.aborted)throw new Error('Scoped request was cancelled');
    const init={method:operation==='context'?'GET':'POST',redirect:'error',signal:combined,
      headers:{authorization:'Bearer '+this.#token,accept:'application/json'}};
    if(init.method==='POST'){init.headers['content-type']='application/json';init.body=JSON.stringify(args);}
    let response;
    try{response=await this.#fetch(this.#origin+'/api/harness-workflows/'+this.#domain+'/'+operation,init);}
    catch{throw new Error(combined.aborted?'Scoped request was cancelled':'Scoped read service is unavailable');}
    if(response.status!==200)throw new Error('Scoped read request was refused (status '+response.status+')');
    if(!response.headers.get('content-type')?.startsWith('application/json'))throw new Error('Scoped result format is invalid');
    const declared=response.headers.get('content-length');
    if(declared!==null&&(!/^\d+$/.test(declared)||Number(declared)>65536))throw new Error('Scoped result is too large');
    const reader=response.body?.getReader();if(!reader)throw new Error('Scoped result is unavailable');
    const chunks=[];let length=0;
    try{
      while(true){const {value,done}=await reader.read();if(done)break;length+=value.length;
        if(length>65536){await reader.cancel();throw new Error('oversized');}chunks.push(value);}
      if(combined.aborted)throw new Error('cancelled');
      const bytes=new Uint8Array(length);let offset=0;for(const chunk of chunks){bytes.set(chunk,offset);offset+=chunk.length;}
      return validateResult(JSON.parse(new TextDecoder('utf-8',{fatal:true}).decode(bytes)),this.#domain,this.#caseId,view,this.#synthetic);
    }catch{throw new Error('Scoped read service returned an invalid result');}
    finally{reader.releaseLock();}
    }finally{deadline.dispose();}
  }
}

