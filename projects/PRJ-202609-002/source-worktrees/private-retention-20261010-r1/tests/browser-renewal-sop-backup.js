// Actual authenticated GET envelopes; private full synthetic backup stays in D.
async (page) => {
  const origin='http://127.0.0.1:18890';if(page.url()!==origin+'/')throw new Error('Owned loopback page required');
  const get=async path=>{const response=await page.request.get(origin+path);if(!response.ok())throw new Error('Backup GET refused');return response.json();};
  const admin=await get('/api/admin/export'),workflow=await get('/api/workflows/admin/export');
  const native=admin.payload.records.filter(row=>row.kind==='renewal'&&JSON.parse(row.data).code.startsWith('TEST-WEB-REN-0928-'));
  const cases=(await get('/api/workflows/admin/cases')).filter(row=>native.some(source=>source.id===row.data.binding?.id));
  if(native.length!==2||cases.length!==3||cases.some(row=>!row.business_check.closed_current))throw new Error('Exactly completed synthetic fixture required');
  const fixture={synthetic:true,adminSHA:admin.sha256,workflowSHA:workflow.sha256,
    cases:cases.map(row=>({id:row.id,native_id:row.data.binding.id,cycle_id:row.data.binding.cycle_id,period_no:row.data.binding.period_no,branch:row.business_check.subject.decision}))};
  const pending=page.waitForEvent('download');
  await page.evaluate(backup=>{
    const link=document.createElement('a'),url=URL.createObjectURL(new Blob([JSON.stringify(backup)],{type:'application/json'}));
    link.href=url;link.download='browser-backup.json';link.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
  },{admin,workflow,fixture});
  await (await pending).saveAs('D:/CodexRuntime/function-agents-integration/renewal-sop-browser-data-20260928-03/browser-backup-after-scan.json');
  return {status:'PASS',fixture,administrativeRecords:admin.payload.records.length,workflowRecords:workflow.payload.records.length,
    scope:'Two complete synthetic store envelopes. No password/profile/production data. Not independent cycle ZIP import.'};
}
