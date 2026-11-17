'use strict';
const {readFileSync}=require('node:fs'),testPath=require('node:path');
const harness=process.argv[5]||testPath.join(__dirname,'private_material_lease_guards_runner.js');
const source=readFileSync(harness,'utf8'),marker='\n(async()=>{';
if(source.split(marker).length!==2)throw new Error('Expected the retained single bounded-DOM harness');
let prelude=source.split(marker)[0];
const read="path.join(__dirname,'../web',candidate?'private_candidates.js':'private_people.js')";
if(prelude.split(read).length!==2)throw new Error('Actual module input must remain explicit');
prelude=prelude.replace(read,"path.join(process.argv[4],candidate?'private_candidates.js':'private_people.js')");
const checks=String.raw`
function rejectHeld(error){const chosen=hold;hold=null;chosen.wait.reject(error);}
function expired(){now+=301000;}
function assertExpired(){
    assertLocked();
    assert.equal(unlocked,false,'expiry must explicitly lock the server grant even if the timer has not fired');
    assert.equal(downloads.length,0,'failed private responses must not produce downloads');
    assert(requests.some(item=>item.url.endsWith('/lock')),'the expiry guard must send a lock request');
}
(async()=>{
    const failure=new TypeError('SYNTHETIC failed or unreadable private response');
    if(['open-detail-reject','unlock-detail-reject','detail-body-reject'].includes(scenario)){
        if(scenario==='unlock-detail-reject'){await context.ui.open(subject);await click('lock');}
        pause('/'+subject.id,'GET');
        const opening=scenario==='unlock-detail-reject'?submit(form('unlock')):context.ui.open(subject);
        await flush();
        assert(requests.some(item=>item.url.endsWith('/'+subject.id)&&item.method==='GET'));
        if(scenario==='detail-body-reject'){
            const read=deferred();release({...response({originals:[original]}),json:()=>read.promise});
            await flush();expired();read.reject(failure);
        }else{expired();rejectHeld(failure);}
        let rejected=null;try{await opening;}catch(error){rejected=error;}
        await flush();assertExpired();
        assert.equal(rejected,null,'expired obsolete read errors must not escape into unrelated caller UI');
    }else{
        await context.ui.open(subject);
        if(scenario.startsWith('overdue-')){
            expired();await click(scenario.includes('upload')?'upload':'retention');await flush();assertExpired();
        }else if(scenario==='file-read-reject'){
            await click('upload');const selected=form('upload'),read=deferred();
            selected.elements.original.files[0].arrayBuffer=()=>read.promise;
            const saving=submit(selected);await flush();expired();read.reject(failure);
            await saving;await flush();assertExpired();assert.equal(uploadCount,0);
        }else if(scenario==='late-error-new-dialog'){
            pause('/download');const downloading=click('download');await flush();
            const next={...subject,id:'55555555-5555-4555-8555-555555555555',data:{...subject.data,name:'TEST-NEXT-OWNER'}};
            await context.ui.open(next);const fresh=html,before=notices.length;
            rejectHeld(failure);await downloading;await flush();
            assert.equal(html,fresh,'old owner error must not replace the new private dialog');
            assert.equal(notices.length,before,'old owner error must not claim a current failure');
        }else if(scenario==='error-before-deadline'){
            await click('retention');const selected=form('retention');
            pause('/retention');const saving=submit(selected);await flush();rejectHeld(failure);await saving;
            assert.equal(unlocked,true);assert(!html.includes('资料已锁定'));
            assert(selected.status.textContent.includes('保存结果尚未确认'));
            const first=requests.filter(item=>item.url.endsWith('/retention'))[0];
            selected.elements.reason.value='CHANGED INPUT MUST NOT REPLACE UNKNOWN REQUEST';
            await submit(selected);
            const writes=requests.filter(item=>item.url.endsWith('/retention'));
            assert.equal(writes.length,2);assert.deepEqual(writes[1],first);
            assert(notices.some(item=>item.message.includes('保管设置已记录')));
        }else{
            const download=scenario.startsWith('download-'),upload=scenario.startsWith('upload-');
            const stop=scenario.startsWith('stop-');
            let selected=null;
            if(!download){await click(upload?'upload':stop?'stop':'retention');selected=form(upload?'upload':'retention');selected.dataset.stop=String(stop);}
            pause(download?'/download':upload?'/originals':stop?'/retention/stop':'/retention');
            const pending=download?click('download'):submit(selected);await flush();
            if(scenario.includes('-body-')){
                const body=deferred();
                release({...response(download?null:original),[download?'blob':'json']:()=>body.promise});
                await flush();expired();body.reject(failure);
            }else{expired();rejectHeld(failure);}
            await pending;await flush();assertExpired();
            assert(!notices.some(item=>item.message.includes('已保存')||item.message.includes('已记录')));
        }
    }
    console.log(JSON.stringify({domain,scenario,actual_module:true,real_network_calls:0,browser_or_visual_acceptance:false}));
})().catch(error=>{console.error(error);process.exitCode=1;});
`;
new Function('require','__dirname','process',prelude+'\n'+checks)(require,__dirname,process);
