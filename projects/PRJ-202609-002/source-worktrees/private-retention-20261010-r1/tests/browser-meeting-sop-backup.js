// GET the two actual synthetic store envelopes; save private backup only in D.
async (page) => {
  const origin='http://127.0.0.1:18889';if(page.url()!==origin+'/')throw new Error('Owned loopback tab required');
  const pending=page.waitForEvent('download');
  const proof=await page.evaluate(async()=>{
    const get=async path=>{const r=await fetch(path,{cache:'no-store'});if(!r.ok)throw new Error('Actual backup GET refused');return r.json();};
    const admin=await get('/api/admin/export'),workflow=await get('/api/workflows/admin/export');
    const meeting=admin.payload.records.find(row=>row.kind==='meeting'&&JSON.parse(row.data).code==='TEST-WEB-SOP-0928-01');
    const item=workflow.payload.records.find(row=>row.kind==='workflow_case'&&JSON.parse(row.data).binding?.id===meeting?.id);
    if(!meeting||!item||JSON.parse(item.data).status!=='completed')throw new Error('Explicit completed synthetic fixture required');
    const backup={admin,workflow,fixture:{synthetic:true,meeting_id:meeting.id,case_id:item.id}};
    const link=document.createElement('a'),url=URL.createObjectURL(new Blob([JSON.stringify(backup)],{type:'application/json'}));
    link.href=url;link.download='browser-backup.json';link.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
    return {adminSHA:admin.sha256,workflowSHA:workflow.sha256,meeting_id:meeting.id,case_id:item.id,
      administrativeRecords:admin.payload.records.length,workflowRecords:workflow.payload.records.length};
  });
  await (await pending).saveAs('D:/CodexRuntime/function-agents-integration/meeting-sop-browser-data-20260928-01/browser-backup.json');
  return {status:'PASS',...proof,scope:'Two synthetic stores only; no password, profile or production data. Actual authenticated GETs, not an independent ZIP import.'};
}
