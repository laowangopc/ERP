// Read-only actual browser download, reusable after a restart or empty restore.
async (page) => {
  const origin='http://127.0.0.1:18889',code='TEST-WEB-SOP-0928-01',b=name=>page.getByRole('button',{name,exact:true});
  if(page.url()!==origin+'/')throw new Error('Owned loopback tab required');
  const get=async path=>{const r=await page.request.get(origin+path);if(!r.ok())throw new Error('Proof GET refused');return r.json();};
  const native=(await get('/api/admin/meetings')).find(row=>row.data.code===code);
  const row=(await get('/api/workflows/admin/cases')).find(item=>item.data.binding?.id===native.id);
  if(!row?.business_check.closed_current||native.data.status!=='archived')throw new Error('Current closed fixture required');
  const before=JSON.stringify({native,case:row.data}),path='/api/workflows/admin/cases/'+row.id+'/archive';
  const stamp=Date.now(),folder='output/playwright/',errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  if(!await b('下载会议流程材料包').count()){
    await page.reload();await b('行政事务 行').waitFor();await b('行政事务 行').click();await b('会议决议').click();
    await page.locator('#dialog-body .record').filter({hasText:native.data.title}).getByRole('button',{name:'查看办理',exact:true}).click();
    await b('查看相关会议流程').click();await b('下载会议流程材料包').waitFor();
  }
  const pattern=origin+path;
  await page.route(pattern,route=>route.fulfill({status:409,contentType:'application/json',body:JSON.stringify({detail:'仅模拟只读下载被拒绝，业务记录不变'})}));
  await b('下载会议流程材料包').click();await page.locator('#dialog-error').filter({hasText:'仅模拟只读下载被拒绝'}).waitFor();
  if(await b('下载会议流程材料包').isDisabled())throw new Error('Refused download left disabled button');
  const errorShot=folder+'meeting-sop-download-error-'+stamp+'.png';await page.screenshot({path:errorShot});await page.unroute(pattern);
  await page.evaluate(path=>{
    const original=window.fetch;window.__ownedSopFetch=original;window.__ownedSopProof=null;
    window.fetch=async(...args)=>{
      const response=await original(...args),url=new URL(typeof args[0]==='string'?args[0]:args[0].url,location.href);
      if(url.origin===location.origin&&url.pathname===path&&response.ok){
        const bytes=await response.clone().arrayBuffer();
        const actualSHA=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',bytes))).map(x=>x.toString(16).padStart(2,'0')).join('');
        window.__ownedSopProof={bytes:bytes.byteLength,httpSHA:actualSHA,headerSHA:response.headers.get('X-Content-SHA256')};
      }
      return response;
    };
  },path);
  let download,response,proof;
  try{
    const pending=page.waitForEvent('download'),network=page.waitForResponse(r=>r.url()===origin+path);
    await b('下载会议流程材料包').click();download=await pending;response=await network;
    const zip=folder+'meeting-sop-materials-'+stamp+'.zip';await download.saveAs(zip);
    proof=await page.evaluate(()=>window.__ownedSopProof);
    if(!proof||proof.bytes<4||proof.httpSHA!==proof.headerSHA||response.status()!==200||response.headers()['cache-control']!=='no-store')throw new Error('Exact UI byte/header proof absent');
    if(await page.locator('#dialog-error').textContent())throw new Error('Success did not clear prior error');
    const afterNative=await get('/api/admin/meetings/'+native.id),afterCase=await get('/api/workflows/admin/cases/'+row.id);
    if(JSON.stringify({native:afterNative,case:afterCase.data})!==before)throw new Error('Download modified source or workflow');
    const screenshot=folder+'meeting-sop-download-'+stamp+'.png';await page.screenshot({path:screenshot});
    if(errors.length)throw new Error('Page errors '+errors.join(';'));
    return {status:'PASS',meeting_id:native.id,meeting_version:native.version,case_id:row.id,case_version:row.version,
      zip,...proof,errorShot,screenshot,closed_current:true,pageErrors:errors,
      passed:['read-only 409 retry','exact actual UI response and header SHA','browser saved ZIP','no-store','source and receipts unchanged']};
  }finally{await page.evaluate(()=>{window.fetch=window.__ownedSopFetch;delete window.__ownedSopFetch;delete window.__ownedSopProof;});}
}
