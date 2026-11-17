'use strict';
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const domain=process.argv[2],scenario=process.argv[3],candidate=domain==='candidate';
assert(['employee','candidate'].includes(domain));
const owner=candidate?'private-candidate':'private-people',field=candidate?'candidate_id':'employee_id';
const listeners={},requests=[],notices=[],downloads=[],timers=new Map();
let now=1000,unlocked=true,hold=null,html='',jsonCalls=0,blobCalls=0,uploadCount=0,settingCount=0,logins=0,timerId=0;
const subject={id:'11111111-1111-4111-8111-111111111111',version:4,data:{name:'测试虚构人员',status:'applied'}};
const original={id:'22222222-2222-4222-8222-222222222222',[field]:subject.id,version:2,filename:'测试私密原件.txt',
    category:candidate?'resume':'identity',status:'retained',reason:'测试原件',retention_state:'active',
    retention:{purpose:'测试用途',basis:'verified_other',basis_reference:'测试依据',retain_until:'2029-09-14',consent_confirmed:false}};
const deferred=()=>{let resolve,reject;const promise=new Promise((a,b)=>{resolve=a;reject=b;});return{promise,resolve,reject};};
const detail={open:false,dataset:{},addEventListener:(name,fn)=>listeners['detail:'+name]=fn};
const body={get innerHTML(){return html;},set innerHTML(value){html=value;}};
const esc=value=>String(value??'').replace(/[&<>"']/g,char=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
const response=(value,status=200)=>({ok:status>=200&&status<300,status,
    json:async()=>{jsonCalls++;return value;},blob:async()=>{blobCalls++;return new Blob(['TEST-PRIVATE-DOWNLOAD']);}});
async function network(url,options={}){
    const request={url,method:options.method||'GET',headers:{...options.headers},body:options.body};requests.push(request);
    if(hold&&url.endsWith(hold.suffix)&&request.method===hold.method)return hold.wait.promise;
    if(url.endsWith('/status'))return response({unlocked,count:1,expires_in:300});
    if(url.endsWith('/unlock')){unlocked=true;return response({unlocked:true,expires_in:300});}
    if(url.endsWith('/lock')){unlocked=false;return response({unlocked:false});}
    if(url.endsWith('/audit'))return response([]);
    if(url.endsWith('/download'))return response(null);
    if(url.endsWith('/originals')){
        uploadCount++;
        if(scenario==='upload-known-422')return response({detail:'测试输入拒绝'},422);
        if(scenario==='upload-known-409')return response({detail:'测试旧版本拒绝'},409);
        return response({...original,id:'33333333-3333-4333-8333-333333333333',version:1});
    }
    if(url.endsWith('/retention')||url.endsWith('/retention/stop')){
        settingCount++;
        if(['retention-unknown-409','retention-unknown-422','stop-unknown-409'].includes(scenario)){
            if(settingCount===1)throw new TypeError('测试：请求已经发出，客户端没有响应');
            return response({detail:'测试重试拒绝'},scenario.endsWith('422')?422:409);
        }
        if(scenario==='retention-known-422')return response({detail:'测试设置拒绝'},422);
        if(scenario==='retention-owner-mismatch')return response({...original,[field]:'99999999-9999-4999-8999-999999999999'});
        return response(original);
    }
    return response({originals:[original]});
}
const context={console,Promise,Math,Number,String,Error,Blob,encodeURIComponent,performance:{now:()=>now},
    state:{csrf:'SYNTHETIC-CSRF-A',page:'people',navigationGeneration:1,dialogGeneration:0,dialogOwner:''},
    crypto:{randomUUID:()=> '44444444-4444-4444-8444-'+String(requests.length).padStart(12,'0')},esc,
    notice:(message,error)=>notices.push({message,error}),showLogin:()=>{logins++;context.state.csrf='';detail.open=false;},
    document:{hidden:false,addEventListener:(name,fn)=>listeners[name]=fn,
        querySelector:selector=>selector==='#detail'?detail:selector==='#dialog-body'?body:null,
        createElement:()=>({click(){downloads.push(this.download);}})},
    URL:{createObjectURL:()=> 'blob:synthetic-private',revokeObjectURL:()=>{}},
    setTimeout:(fn,ms)=>{const id=++timerId;timers.set(id,{fn,ms});return id;},clearTimeout:id=>timers.delete(id),
    openDialog:(title,content,selected)=>{html=content;detail.open=true;context.state.dialogOwner=selected;context.state.dialogGeneration++;},
    fetch:network,
    api:async(url,data,extra={},guard=null)=>{
        const result=await network(url,{method:data===undefined?'GET':'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':context.state.csrf,...extra},body:data===undefined?undefined:JSON.stringify(data)});
        if(guard&&!guard())return null;
        if(result.status===401){context.showLogin();return null;}
        const value=await result.json();if(guard&&!guard())return null;
        if(!result.ok){const error=new Error(value.detail);error.status=result.status;throw error;}
        return value;
    },
};
vm.createContext(context);
vm.runInContext(fs.readFileSync(path.join(__dirname,'../web',candidate?'private_candidates.js':'private_people.js'),'utf8')+
    '\nglobalThis.ui='+(candidate?'PrivateCandidatesUI':'PrivatePeopleUI')+';',context);
async function click(action){const button={dataset:{[candidate?'privateCandidate':'privatePeople']:action,id:original.id},disabled:false,isConnected:true};await listeners.click({target:{closest:()=>button}});}
function form(action){
    const elements={original:{files:[{name:'TEST-FIRST.txt',size:4,arrayBuffer:async()=>new Uint8Array([1,2,3,4]).buffer}]},
        category:{value:original.category},reason:{value:'测试第一次说明'},replace:{value:''},confirmed:{checked:true},password:{value:'Synthetic-Test-Password'},
        private_purpose:{value:'测试第一次用途'},private_basis:{value:'verified_other'},private_basis_reference:{value:'测试已核对依据'},
        private_retain_until:{value:'2029-09-14'},private_consent:{checked:false}};
    const status={textContent:''};return{id:owner+'-'+action,isConnected:true,elements,dataset:{id:original.id,stop:String(scenario.startsWith('stop-'))},
        querySelectorAll:()=>Object.values(elements),querySelector:()=>status,status};
}
async function submit(selected){const button={disabled:false,isConnected:true,textContent:'保存'};await listeners.submit({target:selected,submitter:button,preventDefault(){}});return button;}
async function flush(){for(let i=0;i<20;i++)await Promise.resolve();}
function pause(suffix,method='POST'){hold={suffix,method,wait:deferred()};return hold.wait;}
function release(value){const selected=hold;hold=null;selected.wait.resolve(value);}
function assertLocked(){assert(html.includes('资料已锁定'),'expired response must leave the actual private view locked');assert(!html.includes(original.filename));}

(async()=>{
    if(scenario==='delayed-status-expiry'){
        pause('/status','GET');const opening=context.ui.open(subject);await flush();now+=301000;
        release(response({unlocked:true,count:1,expires_in:300}));await opening;assertLocked();
    }else{
        await context.ui.open(subject);
        if(scenario==='delayed-unlock-expiry'){
            await click('lock');pause('/unlock');const opening=submit(form('unlock'));await flush();now+=301000;
            release(response({unlocked:true,expires_in:300}));await opening;assertLocked();
        }else if(['navigation-round-trip','download-deadline','download-back-before-response','late-401-new-session'].includes(scenario)){
            pause('/download');const downloading=click('download');await flush();const readBefore=jsonCalls;
            if(scenario==='navigation-round-trip')context.state.navigationGeneration+=2;
            if(scenario==='download-deadline')now+=301000;
            if(scenario==='download-back-before-response')await click('back');
            if(scenario==='late-401-new-session'){context.state.csrf='SYNTHETIC-CSRF-B';html='TEST-NEW-SESSION';}
            release(response(null,scenario==='late-401-new-session'?401:200));await downloading;
            assert.equal(blobCalls,0,'obsolete or expired response must not read private file bytes');assert.equal(downloads.length,0);assert.equal(logins,0);
            if(scenario==='late-401-new-session'){assert.equal(html,'TEST-NEW-SESSION');assert.equal(jsonCalls,readBefore);}
            if(scenario==='download-deadline')assertLocked();
        }else if(scenario.startsWith('upload-')||scenario==='file-read-deadline'||scenario==='positive-upload'){
            await click('upload');const selected=form('upload');
            if(scenario==='file-read-deadline'){
                const wait=deferred();selected.elements.original.files[0].arrayBuffer=()=>wait.promise;
                const saving=submit(selected);await flush();now+=301000;wait.resolve(new ArrayBuffer(4));await saving;
                assert.equal(uploadCount,0,'expired file read must not send a write');assertLocked();
            }else if(scenario==='upload-read-error'){
                selected.elements.original.files[0].arrayBuffer=async()=>{throw new Error('测试文件读取失败');};await submit(selected);
                assert.equal(uploadCount,0);assert(Object.values(selected.elements).every(item=>!item.disabled));assert(!selected.status.textContent.includes('保存结果尚未确认'));
            }else{
                await submit(selected);
                if(scenario==='positive-upload')assert.equal(notices.filter(item=>item.message.includes('私密原件已保存')).length,1);
                else{assert(Object.values(selected.elements).every(item=>!item.disabled),'known initial rejection must allow correction');assert(!selected.status.textContent.includes('保存结果尚未确认'));}
            }
        }else{
            await click(scenario.startsWith('stop-')?'stop':'retention');const selected=form('retention');
            if(scenario==='retention-back-before-response'){
                pause('/retention');const saving=submit(selected);await flush();await click('back');const currentHTML=html,noticeBefore=notices.length;
                release(response(original));await saving;assert.equal(html,currentHTML);assert.equal(notices.length,noticeBefore,'old form response must not claim a save in a new detail view');
            }else if(scenario.includes('-unknown-')){
                await submit(selected);assert(selected.status.textContent.includes('保存结果尚未确认'));
                assert(Object.values(selected.elements).every(item=>item.disabled));selected.elements.reason.value='测试改动不能替换原请求';
                const first=requests.filter(item=>item.url.includes('/retention'))[0];await submit(selected);
                const sent=requests.filter(item=>item.url.includes('/retention'));assert.equal(sent.length,2);assert.deepEqual(sent[1],first);
                assert(Object.values(selected.elements).every(item=>item.disabled),'a known rejection after an unknown result must not unfreeze or replace the original request');
                assert(selected.status.textContent.includes('保存结果尚未确认'));
            }else{
                await submit(selected);
                if(scenario==='positive-retention')assert.equal(notices.filter(item=>item.message.includes('保管设置已记录')).length,1);
                else if(scenario==='retention-known-422'){assert(Object.values(selected.elements).every(item=>!item.disabled));assert(!selected.status.textContent.includes('保存结果尚未确认'));}
                else if(scenario==='retention-owner-mismatch'){assert(!notices.some(item=>item.message.includes('保管设置已记录')));assert(selected.status.textContent.includes('核对'));}
                else throw new Error('Unknown scenario');
            }
        }
    }
    console.log(JSON.stringify({domain,scenario,actual_module:true,real_network_calls:0,browser_or_visual_acceptance:false}));
})().catch(error=>{console.error(error);process.exitCode=1;});
