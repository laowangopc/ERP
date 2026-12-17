"""Actual public WorkflowUI events with controlled replies; not browser acceptance."""
import json
from pathlib import Path
import shutil
import subprocess

import pytest


RUNNER = r'''
'use strict';
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const source=process.argv[1],scenario=process.argv[2],domain=process.argv[3];
const domains={finance:'财务',legal:'法务',people:'人力',admin:'行政'};
const nextDomain={finance:'legal',legal:'people',people:'admin',admin:'finance'}[domain];
const handlers={},reads=[],writes=[],notices=[],headings=[],buttons=[],pending=new Map();
const content={innerHTML:''},workspace={hidden:false},state={page:'workflows',csrf:'synthetic-session-a'};
let networkCalls=0;
const rawFailure='synthetic-private-trace /internal/failure owner=not-for-ui';
const esc=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const reactMounts=[];const ErpReact={has:page=>page==='workflows',unmount(){},mount(page,host,props){reactMounts.push(props);host.innerHTML='<react-workflows data-tab="'+props.tab+'" data-domain="'+props.domain+'" data-metrics="'+(props.metrics?'yes':'no')+'">'+esc(JSON.stringify(props))+'</react-workflows>';}};
const marker=(d,tag)=>'合成唯一标记 '+d+' '+tag;
const report=(d,tag)=>({active:1,paused:0,completed:1,overdue_steps:0,
  activity:{return_events:0,manual_corrections:0},feedback_counts:{open:0},feedback:[],
  duration:{average_completed_calendar_hours:0,completed_duration_samples:1,unavailable_completed_cases:0,unavailable_cases:0},
  by_template:[{template_name:'合成模板 <img onerror=bad()>',template_revision:1,case_count:1,completed:1,
    return_events:0,manual_corrections:0,open_feedback:0,average_completed_calendar_hours:0,completed_duration_samples:1}],
  case_insights:[{case_id:'synthetic-'+d+'-'+tag,title:marker(d,tag),template_name:'合成模板',template_revision:1,
    status:'completed',elapsed_calendar_hours:0,exception_flags:[],return_events:0,manual_corrections:0,open_feedback:0}]});
function queueRead(url){
  let resolve,reject;
  const promise=new Promise((yes,no)=>{resolve=yes;reject=no;});
  const ticket={promise,resolve,reject,seen:0,url};
  if(!pending.has(url))pending.set(url,[]);pending.get(url).push(ticket);return ticket;
}
const queueMetric=(d=domain)=>queueRead('/api/workflows/'+d+'/metrics');
const context={console,esc,state,window:{ErpReact},heading:(...args)=>headings.push(args),
  notice:(message,error=false)=>notices.push({message,error}),
  $:selector=>selector==='#content'?content:selector==='#workspace'?workspace:null,
  document:{addEventListener:(event,handler)=>(handlers[event]??=[]).push(handler),querySelector:()=>null,querySelectorAll:()=>[]},
  fetch(){networkCalls++;throw Error('Unexpected real network');},
  api:async(url,body)=>{
    reads.push(url);
    if(body!==undefined){writes.push({url,body});throw Error('Unexpected business write');}
    const ticket=pending.get(url)?.shift();
    if(ticket){ticket.seen++;return ticket.promise;}
    if(url.endsWith('/metrics'))return report(url.split('/')[3],'default');
    return [];
  }};
vm.createContext(context);
vm.runInContext(fs.readFileSync(source,'utf8')+'\nglobalThis.actualUI=WorkflowUI;',context);
const flush=async()=>{for(let i=0;i<20;i++)await Promise.resolve();};
async function changeDomain(value){
  const target={id:'wf-domain',value,matches:()=>false};
  for(const handler of handlers.change)await handler({target});
  await flush();
}
function click(value,action='tab'){
  const button={dataset:{wf:action,value},disabled:false,isConnected:true};buttons.push(button);
  const completion=Promise.all(handlers.click.map(handler=>handler({target:{closest:selector=>selector==='button[data-wf]'?button:null}})));
  return {button,completion};
}
async function beginReview(){const result=click('review');await flush();return result;}
function currentReview(d,tag){
  // The list is the React page 'workflows'; its formatting is covered by WorkflowWorkspace.test.tsx.
  assert(content.innerHTML.includes('data-tab="review" data-domain="'+d+'" data-metrics="yes"'),content.innerHTML);
  assert(content.innerHTML.includes(marker(d,tag)),content.innerHTML);
  const shown=reactMounts.at(-1).metrics;
  assert.equal(shown.duration.average_completed_calendar_hours,0);assert.equal(shown.duration.completed_duration_samples,1);
  assert(!content.innerHTML.includes('<img'));
}
function currentTab(value,d=domain){
  assert(content.innerHTML.includes('data-tab="'+value+'" data-domain="'+d+'"'),content.innerHTML);
  assert(!content.innerHTML.includes(marker(domain,'old')),content.innerHTML);
}
function noRawFailure(){
  assert(!content.innerHTML.includes(rawFailure));
  assert(!notices.some(item=>item.message.includes(rawFailure)));
}
function noError(){assert(!notices.some(item=>item.error&&item.message),JSON.stringify(notices));noRawFailure();}
async function settle(ticket,read,{error=false,d=domain,tag='old'}={}){
  assert.equal(ticket.seen,1,'Must control an actual module request');
  if(error)ticket.reject(Error(rawFailure));else ticket.resolve(report(d,tag));
  await read.completion;await flush();
}
(async()=>{
  await context.actualUI.render();await changeDomain(domain);
  if(scenario==='normal'){
    const read=await beginReview();await read.completion;currentReview(domain,'default');noError();
  }else if(scenario.startsWith('cross-domain-')||scenario.startsWith('roundtrip-')){
    const old=queueMetric(),read=await beginReview();
    await changeDomain(nextDomain);
    if(scenario.startsWith('roundtrip-'))await changeDomain(domain);
    const expected=scenario.startsWith('roundtrip-')?domain:nextDomain;
    await settle(old,read,{error:scenario.endsWith('-error')});
    currentReview(expected,'default');assert(!content.innerHTML.includes(marker(domain,'old')));noError();
  }else if(scenario.startsWith('tab-cases-')||scenario.startsWith('tab-templates-')){
    const old=queueMetric(),read=await beginReview();
    const selected=scenario.startsWith('tab-cases-')?'cases':'templates';
    await click(selected).completion;
    await settle(old,read,{error:scenario.endsWith('-error')});currentTab(selected);noError();
  }else if(scenario.startsWith('concurrent-')){
    const old=queueMetric(),first=await beginReview(),fresh=queueMetric(),second=await beginReview();
    if(scenario==='concurrent-old-first'){
      await settle(old,first);assert(!content.innerHTML.includes(marker(domain,'old')));
      await settle(fresh,second,{tag:'fresh'});currentReview(domain,'fresh');noError();
    }else if(scenario==='concurrent-current-error'){
      await settle(fresh,second,{error:true});const afterError=content.innerHTML;
      const currentNotice=notices.at(-1);
      assert(currentNotice?.error&&/复盘.*(刷新|重新读取)/.test(currentNotice.message),JSON.stringify(notices));
      await settle(old,first);assert.equal(content.innerHTML,afterError);assert.equal(notices.at(-1),currentNotice);noRawFailure();
    }else{
      await settle(fresh,second,{tag:'fresh'});currentReview(domain,'fresh');
      await settle(old,first,{error:scenario.endsWith('-error')});currentReview(domain,'fresh');
      assert(!content.innerHTML.includes(marker(domain,'old')));noError();
    }
  }else if(scenario.startsWith('refresh-')){
    const old=queueMetric(),read=await beginReview(),fresh=queueMetric();
    const refreshing=click('', 'reload');await flush();
    await settle(fresh,refreshing,{tag:'fresh'});currentReview(domain,'fresh');
    await settle(old,read,{error:scenario.endsWith('-error')});currentReview(domain,'fresh');noError();
  }else if(scenario.startsWith('leave-')||scenario==='leave-return'){
    const old=queueMetric(),read=await beginReview();state.page='overview';content.innerHTML='合成其他页面';
    if(scenario==='leave-return'){
      state.page='workflows';await context.actualUI.render();currentReview(domain,'default');
    }
    const expected=content.innerHTML;
    await settle(old,read,{error:scenario==='leave-error'});assert.equal(content.innerHTML,expected);noError();
  }else if(scenario.startsWith('session-')||scenario.startsWith('hidden-')){
    const old=queueMetric(),read=await beginReview();
    if(scenario.startsWith('session-'))state.csrf='synthetic-session-b';else workspace.hidden=true;
    content.innerHTML='合成已退出页面';
    await settle(old,read,{error:scenario.endsWith('-error')});assert.equal(content.innerHTML,'合成已退出页面');noError();
  }else if(scenario==='current-error-retry'){
    const old=queueMetric(),read=await beginReview();await settle(old,read,{error:true});
    const message=notices.at(-1);assert(message?.error&&/复盘.*(刷新|重新读取)/.test(message.message));noRawFailure();
    assert(!content.innerHTML.includes('data-metrics="yes"'));
    const retry=await beginReview();await retry.completion;currentReview(domain,'default');
    assert(!notices.at(-1)?.message,'Successful retry must not leave the failed read notice');
  }else if(scenario==='pending-clears-old'){
    await (await beginReview()).completion;currentReview(domain,'default');
    const old=queueMetric(),read=await beginReview();
    assert(!content.innerHTML.includes(marker(domain,'default')),'Old metrics must not look current during a new read');
    assert(content.innerHTML.includes('data-tab="review"'));
    await settle(old,read,{tag:'fresh'});currentReview(domain,'fresh');noError();
  }else if(scenario==='detached-button'){
    const old=queueMetric(),read=await beginReview();assert.equal(read.button.disabled,true);read.button.isConnected=false;
    await settle(old,read,{tag:'fresh'});currentReview(domain,'fresh');assert.equal(read.button.disabled,true);noError();
  }else if(scenario==='render-stale-review'){
    await (await beginReview()).completion;
    const old=queueMetric(),rendering={completion:context.actualUI.render()};await flush();
    const fresh=queueMetric(),read=await beginReview();await settle(fresh,read,{tag:'fresh'});
    await settle(old,rendering);currentReview(domain,'fresh');assert(!content.innerHTML.includes(marker(domain,'old')));noError();
  }else if(scenario==='render-current-error'||scenario==='render-stale-error'||scenario==='render-session-error'){
    const old=queueRead('/api/workflows/'+domain+'/cases'),rendering={completion:context.actualUI.render()};await flush();
    if(scenario==='render-stale-error')await changeDomain(nextDomain);
    if(scenario==='render-session-error'){state.csrf='synthetic-session-b';content.innerHTML='合成已退出页面';}
    const before=content.innerHTML;await settle(old,rendering,{error:true});
    if(scenario==='render-current-error')assert(/流程.*未读取/.test(content.innerHTML)&&content.innerHTML.includes('重新读取'));
    else assert.equal(content.innerHTML,before);
    noRawFailure();assert.equal(notices.length,0);
  }else throw Error('Unknown scenario '+scenario);
  assert.equal(writes.length,0);assert.equal(networkCalls,0);
  assert(reads.every(url=>url.startsWith('/api/workflows/')));
  for(const button of buttons)if(button.isConnected)assert.equal(button.disabled,false);
  assert([...pending.values()].every(queue=>queue.length===0));noRawFailure();
  console.log(JSON.stringify({actual_module:true,domain,scenario,business_writes:0,real_network_calls:0,browser_or_visual_acceptance:false}));
})().catch(error=>{console.error(error.stack);process.exitCode=1;});
'''


SCENARIOS = [
    'normal', 'cross-domain-success', 'cross-domain-error', 'roundtrip-success',
    'roundtrip-error', 'tab-cases-success', 'tab-cases-error',
    'tab-templates-success', 'tab-templates-error', 'concurrent-success',
    'concurrent-error', 'concurrent-current-error', 'concurrent-old-first',
    'refresh-success', 'refresh-error', 'leave-success', 'leave-error',
    'leave-return', 'session-success', 'session-error', 'hidden-success',
    'hidden-error', 'current-error-retry', 'pending-clears-old',
    'detached-button', 'render-stale-review', 'render-current-error',
    'render-stale-error', 'render-session-error',
]


@pytest.mark.parametrize('domain', ['finance', 'legal', 'people', 'admin'])
@pytest.mark.parametrize('scenario', SCENARIOS)
def test_review_response_belongs_to_current_view_and_session(domain, scenario):
    node = shutil.which('node')
    assert node, 'Existing Node is required; no skipping or installation'
    source = Path(__file__).resolve().parents[1] / 'web/workflows.js'
    result = subprocess.run([node, '-e', RUNNER, str(source), scenario, domain],
                            capture_output=True, text=True, encoding='utf-8', timeout=20)
    assert result.returncode == 0, result.stdout + '\n' + result.stderr
    assert json.loads(result.stdout) == {
        'actual_module': True, 'domain': domain, 'scenario': scenario,
        'business_writes': 0, 'real_network_calls': 0,
        'browser_or_visual_acceptance': False,
    }
