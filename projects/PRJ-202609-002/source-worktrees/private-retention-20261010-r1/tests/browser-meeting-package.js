// Reusable read-only package proof on original, restarted or restored private data.
async (page) => {
  if(page.url()!=='http://127.0.0.1:18888/')throw new Error('Owned loopback tab required');
  const b=name=>page.getByRole('button',{name,exact:true}),errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  if(!await page.locator('dialog .meeting-package').count()){
    await b('行政事务 行').click();await b('会议决议').click();
    await page.locator('#dialog-body .record').filter({hasText:'虚构会议原件核对-02'}).getByRole('button',{name:'查看办理',exact:true}).click();
  }
  await b('下载会议材料 ZIP').waitFor();
  const stamp=String(Date.now()),folder='output/playwright/',pattern='**/api/admin/meetings/*/archive.zip';
  const source=await (await page.request.get('http://127.0.0.1:18888/api/admin/meetings')).json();
  const row=source.find(item=>item.data.code==='TEST-WEB-MAT-0928-02'),before=JSON.stringify(row);
  if(row.data.status!=='archived')throw new Error('Actually archived meeting required');
  await page.route(pattern,route=>route.fulfill({status:409,contentType:'application/json',body:JSON.stringify({detail:'仅模拟下载拒绝，不能修改业务记录'})}));
  await b('下载会议材料 ZIP').click();
  await page.locator('#dialog-error').filter({hasText:'会议材料包暂不能下载'}).waitFor();
  if(await b('下载会议材料 ZIP').isDisabled())throw new Error('Failed download left button disabled');
  const rect=await page.locator('#dialog-error').boundingBox(),header=await page.locator('.dialog-heading').boundingBox();
  if(!rect||rect.y<header.y+header.height-1||rect.y+rect.height>900)throw new Error('Download error not visible beside dialog header');
  const errorShot=folder+'meeting-package-error-'+stamp+'.png';await page.screenshot({path:errorShot});await page.unroute(pattern);
  // Chrome's download-associated response.body() can be empty. Measure a
  // clone of the exact fetch used by this UI, not a second archive request.
  await page.evaluate(id=>{
    const originalFetch=window.fetch,target='/api/admin/meetings/'+id+'/archive.zip';
    window.__ownedMeetingOriginalFetch=originalFetch;window.__ownedMeetingZipProof=null;
    window.fetch=async (...args)=>{
      const response=await originalFetch(...args),url=new URL(typeof args[0]==='string'?args[0]:args[0].url,location.href);
      if(url.origin===location.origin&&url.pathname===target&&response.ok){
        const raw=await response.clone().arrayBuffer();
        const sha=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',raw))).map(x=>x.toString(16).padStart(2,'0')).join('');
        window.__ownedMeetingZipProof={bytes:raw.byteLength,httpSHA:sha};
      }
      return response;
    };
  },row.id);
  const downloadPromise=page.waitForEvent('download'),responsePromise=page.waitForResponse(r=>r.url().endsWith('/'+row.id+'/archive.zip'));
  await b('下载会议材料 ZIP').click();const download=await downloadPromise,response=await responsePromise;
  const zip=folder+'meeting-package-'+stamp+'.zip';await download.saveAs(zip);
  const proof=await page.evaluate(()=>{const proof=window.__ownedMeetingZipProof;window.fetch=window.__ownedMeetingOriginalFetch;delete window.__ownedMeetingZipProof;delete window.__ownedMeetingOriginalFetch;return proof;});
  if(!proof||proof.bytes<4||proof.httpSHA==='e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855')throw new Error('Exact UI response byte/digest proof absent');
  if(response.status()!==200||response.headers()['cache-control']!=='no-store'||await page.locator('#dialog-error').textContent())throw new Error('Successful retry not clean/read-only download');
  const after=(await (await page.request.get('http://127.0.0.1:18888/api/admin/meetings')).json()).find(item=>item.id===row.id);
  if(JSON.stringify(after)!==before)throw new Error('Package download changed meeting state');
  const desktop=folder+'meeting-package-desktop-'+stamp+'.png';await page.screenshot({path:desktop});
  await page.setViewportSize({width:390,height:844});
  const layout=await page.evaluate(()=>({body:document.documentElement.scrollWidth,viewport:innerWidth,dialog:document.querySelector('dialog').clientWidth,scroll:document.querySelector('dialog').scrollWidth}));
  if(layout.body>layout.viewport||layout.scroll>layout.dialog+1)throw new Error('Meeting narrow layout overflows');
  await b('下载会议材料 ZIP').scrollIntoViewIfNeeded();const narrow=folder+'meeting-package-narrow-'+stamp+'.png';await page.screenshot({path:narrow});
  for(const key of ['Tab','Shift+Tab']){await page.keyboard.press(key);if(!await page.evaluate(()=>document.querySelector('dialog').contains(document.activeElement)))throw new Error('Dialog keyboard focus escaped');}
  await page.keyboard.press('Escape');await page.getByRole('dialog').waitFor({state:'hidden'});
  await page.setViewportSize({width:1280,height:900});await b('会议决议').click();
  await page.locator('#dialog-body .record').filter({hasText:'虚构旧文本会议'}).getByRole('button',{name:'查看办理',exact:true}).click();
  await page.getByText('旧文本会议：保留原办理口径。',{exact:false}).waitFor();
  if(await b('上传会议原件').count()||await b('更正纪要').count()||await b('下载会议材料 ZIP').count())throw new Error('Legacy text meeting given new evidence/archive claims');
  const legacy=folder+'meeting-legacy-'+stamp+'.png';await page.screenshot({path:legacy});
  await b('返回会议列表').click();await page.locator('#dialog-body .record').filter({hasText:'虚构会议原件核对-02'}).getByRole('button',{name:'查看办理',exact:true}).click();
  if(errors.length)throw new Error('Page JavaScript errors: '+errors.join(';'));
  return {status:'PASS',id:row.id,version:row.version,zip,...proof,
    contentDisposition:response.headers()['content-disposition'],errorShot,desktop,narrow,legacy,layout,
    passed:['mock 409 visible','retry restores button and clears error','actual browser ZIP saved','record unchanged','390px layout','keyboard focus','legacy not upgraded'],pageErrors:errors};
}
