// Read-only real UI recovery check. The backup JSON is supplied only from the owned D fixture.
async (page) => {
  const origin='http://127.0.0.1:18890';if(page.url()!==origin+'/')throw new Error('Owned loopback page required');
  const b=name=>page.getByRole('button',{name,exact:true}),errors=[],results=[],stamp=Date.now();
  page.on('pageerror',error=>errors.push(error.message));
  await page.reload();
  await page.getByRole('button',{name:/^(登录工作台|行政事务 行)$/}).first().waitFor();
  const reauthenticated=await b('登录工作台').isVisible();
  if(reauthenticated){await page.getByLabel('账户密码',{exact:true}).fill('Synthetic-Test-2026!');await b('登录工作台').click();}
  await b('行政事务 行').waitFor();
  const get=async path=>{const response=await page.request.get(origin+path);if(!response.ok())throw new Error('Recovery proof GET refused');return response.json();};
  const admin=await get('/api/admin/export'),workflow=await get('/api/workflows/admin/export');
  const natives=(await get('/api/admin/renewals')).filter(row=>row.data.code.startsWith('TEST-WEB-REN-0928-'));
  const cases=(await get('/api/workflows/admin/cases')).filter(row=>natives.some(native=>native.id===row.data.binding?.id));
  if(natives.length!==2||cases.length!==3||cases.some(row=>!row.business_check.closed_current))throw new Error('Restored pinned cycles absent or stale');
  for(const row of cases){
    const native=natives.find(native=>native.id===row.data.binding.id),path='/api/workflows/admin/cases/'+row.id+'/archive';
    if(await page.getByRole('dialog').isVisible())await b('关闭详情').click();
    await b('行政事务 行').click();await b('证照与服务续期').click();
    await page.locator('#dialog-body .record').filter({hasText:native.data.title}).getByRole('button',{name:'查看办理',exact:true}).click();
    await page.locator('[data-renew-action="workflow"][data-cycle-id="'+row.data.binding.cycle_id+'"]').click();await b('下载续期流程材料包').waitFor();
    await b('打开原期限台账').click();await b('返回流程并刷新').waitFor();
    if(await page.locator('#dialog-body .wf-case-intro .eyebrow').textContent()!=='第 '+row.data.binding.period_no+' 轮 · 该轮已办结')throw new Error('Recovery view selected wrong cycle state');
    if(await b('开始本轮续办或停用').count()||await b('上传材料或结果凭证').count())throw new Error('Restored old cycle allowed a new native operation');
    await b('返回流程并刷新').click();await b('下载续期流程材料包').waitFor();
    // CDP may expose an empty consumed fetch body. Clone the same actual UI response,
    // then independently compare the browser-saved file from the trusted collector.
    await page.evaluate(path=>{
      window.__renewRecoveryFetch=window.fetch;window.__renewRecoveryProof=null;
      window.fetch=async(...args)=>{
        const response=await window.__renewRecoveryFetch(...args),url=new URL(typeof args[0]==='string'?args[0]:args[0].url,location.href);
        if(url.origin===location.origin&&url.pathname===path&&response.ok){
          const bytes=await response.clone().arrayBuffer();
          const httpSHA=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',bytes))).map(value=>value.toString(16).padStart(2,'0')).join('');
          window.__renewRecoveryProof={bytes:bytes.byteLength,httpSHA,headerSHA:response.headers.get('X-Content-SHA256')};
        }return response;
      };
    },path);
    try{
      const pending=page.waitForEvent('download'),network=page.waitForResponse(response=>response.url()===origin+path);
      await b('下载续期流程材料包').click();const download=await pending,response=await network;
      const zip='output/playwright/renewal-recovery-'+row.id+'-'+stamp+'.zip';await download.saveAs(zip);
      const proof=await page.evaluate(()=>window.__renewRecoveryProof);
      if(response.status()!==200||!proof||proof.bytes<4||proof.httpSHA!==proof.headerSHA||response.headers()['cache-control']!=='no-store')throw new Error('Same actual recovery response has no valid byte/header proof');
      results.push({case_id:row.id,native_id:native.id,cycle_id:row.data.binding.cycle_id,period_no:row.data.binding.period_no,closed_current:true,zip,...proof});
    }finally{await page.evaluate(()=>{window.fetch=window.__renewRecoveryFetch;delete window.__renewRecoveryFetch;delete window.__renewRecoveryProof;});}
  }
  if((await get('/api/admin/export')).sha256!==admin.sha256||(await get('/api/workflows/admin/export')).sha256!==workflow.sha256)throw new Error('Recovery reads/downloads changed stored source facts');
  const screenshot='output/playwright/renewal-recovery-'+stamp+'.png';await page.screenshot({path:screenshot});
  if(errors.length)throw new Error('Recovery browser exception '+errors.join(';'));
  return {status:'PASS',reauthenticated,adminSHA:admin.sha256,workflowSHA:workflow.sha256,results,screenshot,pageErrors:errors,
    scope:'Read-only pinned periods, source and return, actual downloads and unchanged full synthetic envelopes. Compare the SHA against the actual backup separately.'};
}
