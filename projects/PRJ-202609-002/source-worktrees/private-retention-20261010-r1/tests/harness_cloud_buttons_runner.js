'use strict';
const vm=require('node:vm'),fs=require('node:fs'),assert=require('node:assert/strict');
const {randomUUID}=require('node:crypto');
const scenario=process.argv[3],cloud=!scenario.startsWith('local_');
const elements=new Map(),listeners=new Map();let panel=null,created=0;
const id='6abca737-3ff7-405c-8c93-11516958b2f2';
const element=name=>{
  if(!elements.has(name))elements.set(name,{id:name,value:'',checked:false,disabled:false,hidden:false,
    textContent:'',innerHTML:'',className:'',focus(){}});
  return elements.get(name);
};
const document={
  querySelector(selector){
    if(selector==='#harness-panel')return panel;
    if(selector==='#content')return {prepend(value){panel=value;}};
    if(selector.startsWith('#harness-panel #'))return element(selector.slice('#harness-panel #'.length));
    throw new Error('Unexpected selector '+selector);
  },
  createElement(){return {id:'',innerHTML:'',className:''};},
  addEventListener(name,callback){if(!listeners.has(name))listeners.set(name,[]);listeners.get(name).push(callback);}
};
const context={window:{},document,state:{page:'agents',csrf:'synthetic-csrf'},realData:false,
  esc:value=>String(value),crypto:{randomUUID},showLogin(){throw new Error('Unexpected login');},
  async fetch(path,options){
    let value;
    if(path==='/api/agents/harness/status')value={configured:true,requires_cloud_consent:cloud,allowed_cloud_domains:['admin']};
    else if(path.endsWith('/workflow-cases'))value=[{id,title:'合成事项'}];
    else if(path.includes('harness-step-proposals'))value=[];
    else if(path.startsWith('/api/workflows/'))value={id,version:1};
    else if(path.endsWith('/harness-conversations')&&options.method==='POST'){
      created++;value={id:'synthetic-conversation',domain:'admin',version:1,active:true,turns:[]};
    }else if(path.endsWith('/harness-conversations/synthetic-conversation/close'))value={closed:true};
    else if(path.endsWith('/harness-conversations/synthetic-conversation'))value={id:'synthetic-conversation',domain:'admin',version:2,active:false,turns:[]};
    else if(path.includes('/harness-conversations?'))value=[];
    else throw new Error('Unexpected fetch '+path);
    return {ok:true,status:200,async json(){return value;}};
  }
};
vm.runInNewContext(fs.readFileSync(process.argv[2],'utf8'),context,{timeout:2000});
const settle=async()=>{for(let n=0;n<20;n++)await Promise.resolve();};
const change=async name=>{for(const callback of listeners.get('change')||[])callback({target:element(name)});await settle();};
const submit=async name=>{for(const callback of listeners.get('submit')||[])callback({target:element(name),preventDefault(){},stopImmediatePropagation(){}});await settle();};
(async()=>{
  context.window.HarnessUI.render();await settle();
  element('harness-case').value=id;await change('harness-case');
  const read=element('harness-consent'),remote=element('harness-cloud-consent'),start=element('harness-start');
  if(scenario==='local_default')assert.equal(start.disabled,true,'Read consent must gate the local start button too');
  else if(scenario==='local_enabled'){read.checked=true;await change(read.id);assert.equal(start.disabled,false);}
  else if(scenario==='read_only'){read.checked=true;await change(read.id);assert.equal(start.disabled,true);}
  else if(scenario==='cloud_only'){remote.checked=true;await change(remote.id);assert.equal(start.disabled,true,'Cloud permission alone must not visually enable start');}
  else if(scenario==='unchecked_handler_rejects'){
    remote.checked=true;await change(remote.id);start.disabled=false;await submit('harness-start-form');assert.equal(created,0);
  }else{
    read.checked=true;await change(read.id);remote.checked=true;await change(remote.id);assert.equal(start.disabled,false);
    if(scenario==='read_revoked'){read.checked=false;await change(read.id);assert.equal(start.disabled,true,'Unchecking read must immediately disable start');}
    else if(scenario==='case_reloaded'){
      await change('harness-case');assert.equal(read.checked,false);assert.equal(remote.checked,false);assert.equal(start.disabled,true);
    }else if(scenario==='closed'){
      await submit('harness-start-form');assert.equal(created,1);
      const button={dataset:{harness:'close'}};
      for(const callback of listeners.get('click')||[])callback({target:{closest(){return button;}},stopImmediatePropagation(){}});
      await settle();assert.equal(read.checked,false);assert.equal(remote.checked,false,'Closing must require fresh cloud confirmation');assert.equal(start.disabled,true);
    }else assert.equal(scenario,'both');
  }
  process.stdout.write(JSON.stringify({scenario,passed:true,real_browser:false}));
})().catch(error=>{process.stderr.write(String(error.stack));process.exitCode=1;});
