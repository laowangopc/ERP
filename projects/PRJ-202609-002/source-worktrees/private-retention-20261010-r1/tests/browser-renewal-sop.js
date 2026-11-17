// Actual UI mutations on a fresh synthetic loopback fixture; proof APIs are GET-only.
async (page) => {
  const origin='http://127.0.0.1:18890',prefix='TEST-WEB-REN-0928-',folder='output/playwright/';
  if(page.url()!==origin+'/')throw new Error('Owned loopback page required');
  const b=name=>page.getByRole('button',{name,exact:true}),f=name=>page.getByLabel(name,{exact:true});
  const e=name=>page.getByRole('checkbox',{name,exact:false});
  const confirm='我已核对以上内容，确认记录本次操作。';
  const synthetic='我确认这里只填写测试资料，不含真实人员或合同信息。';
  const errors=[],shots=[],packages=[],results=[],stamp=Date.now();
  page.on('pageerror',error=>errors.push(error.message));
  const get=async path=>{const response=await page.request.get(origin+path);if(!response.ok())throw new Error('Proof GET refused '+response.status());return response.json();};
  const shot=async name=>{const path=folder+'renewal-sop-'+name+'-'+stamp+'.png';await page.screenshot({path});shots.push(path);};
  let nativePath='',casePath='';
  const native=async()=>(await get(nativePath)).record;
  const workflow=()=>get(casePath);
  async function openNative(row){
    if(await page.getByRole('dialog').isVisible())await b('关闭详情').click();
    await b('行政事务 行').click();await b('证照与服务续期').click();
    await page.locator('#dialog-body .record').filter({hasText:row.data.title}).getByRole('button',{name:'查看办理',exact:true}).click();
  }
  async function createNative(code,title){
    if((await get('/api/admin/renewals')).some(row=>row.data.code===code))throw new Error('Fresh fixture only; preserve partial data, never reset');
    if(await page.getByRole('dialog').isVisible())await b('关闭详情').click();
    await b('行政事务 行').click();await b('证照与服务续期').click();await b('建立期限台账').click();
    await f('事项类别').selectOption('service');await f('事项编号').fill(code);await f('事项名称').fill(title);
    await f('发证方、出租方或服务商').fill('虚构服务方');await f('内部负责人').fill('虚构负责人');
    await f('当前期限开始').fill('2026-01-01');await f('当前期限结束').fill('2026-09-30');
    await f('当前周期费用（元）').fill('1200.00');await f('台账说明').fill('仅虚构资料，逐周期核对准备材料、本人决定和独立实际结果');await f(synthetic).check();
    const pending=page.waitForResponse(response=>response.request().method()==='POST'&&response.url()===origin+'/api/admin/renewals');
    await b('保存台账').click();if((await pending).status()!==200)throw new Error('Native create refused');await b('开始本轮续办或停用').waitFor();
    const row=(await get('/api/admin/renewals')).find(row=>row.data.code===code);nativePath='/api/admin/renewals/'+row.id;return row;
  }
  async function submitNative(){
    if(await f(confirm).count())await f(confirm).check();
    const pending=page.waitForResponse(response=>response.request().method()==='POST'&&response.url().startsWith(origin+nativePath+'/'));
    await page.locator('#renew-command button.primary').click();if((await pending).status()!==200)throw new Error('Native command refused');
    await page.locator('#renew-command').waitFor({state:'hidden'});await page.locator('#dialog-body .wf-case-intro').waitFor();
  }
  async function upload(filename){
    await b('上传材料或结果凭证').click();
    await f('选择原件').setInputFiles('Z:/mingshu/01-研发与技术负责人/项目/PRJ-202609-002/integration/tests/fixtures/renewals/'+filename);
    await f('原件用途').fill('仅虚构资料，准备与实际结果分别留存，保留全部已上传文件');await submitNative();
  }
  async function source(){await b('打开原期限台账').click();await b('返回流程并刷新').waitFor();}
  async function back(){await b('返回流程并刷新').click();await b('打开原期限台账').waitFor();}
  async function observe(key){
    const before=JSON.stringify(await native());await page.locator('[data-wf="step"][data-value="'+key+'"]').click();
    await f('本次说明或原因').fill('本人对照具体周期实际资料核对 '+key);
    await f('办理结果依据（人工核对记录）').fill('仅虚构资料，对照该轮原台账和实际原件，不代办决定、付款或外部通知');await f(confirm).check();
    const pending=page.waitForResponse(response=>response.request().method()==='POST'&&response.url()===origin+casePath+'/action');
    await b('确认已核对').click();if((await pending).status()!==200)throw new Error('Observation refused '+key);await b('打开原期限台账').waitFor();
    const row=await workflow();if(row.data.steps[key].status!=='done'||row.data.steps[key].result.business.observational!==true)throw new Error('Observation receipt absent');
    if(JSON.stringify(await native())!==before)throw new Error('Observation mutated the native business');
  }
  async function download(name){
    const before=JSON.stringify({native:await native(),case:(await workflow()).data}),path=casePath+'/archive';
    await page.evaluate(path=>{
      window.__renewOriginalFetch=window.fetch;window.__renewDownloadProof=null;
      window.fetch=async(...args)=>{
        const response=await window.__renewOriginalFetch(...args),url=new URL(typeof args[0]==='string'?args[0]:args[0].url,location.href);
        if(url.origin===location.origin&&url.pathname===path&&response.ok){
          const bytes=await response.clone().arrayBuffer();
          const httpSHA=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',bytes))).map(value=>value.toString(16).padStart(2,'0')).join('');
          window.__renewDownloadProof={bytes:bytes.byteLength,httpSHA,headerSHA:response.headers.get('X-Content-SHA256')};
        }return response;
      };
    },path);
    try{
      const saved=page.waitForEvent('download'),pending=page.waitForResponse(response=>response.url()===origin+path);
      await b('下载续期流程材料包').click();const file=await saved,response=await pending;
      const zip=folder+'renewal-sop-'+name+'-'+stamp+'.zip';await file.saveAs(zip);
      const proof=await page.evaluate(()=>window.__renewDownloadProof);
      if(response.status()!==200||response.headers()['cache-control']!=='no-store'||!proof||proof.httpSHA!==proof.headerSHA)throw new Error('Exact browser package bytes/header proof absent');
      if(JSON.stringify({native:await native(),case:(await workflow()).data})!==before)throw new Error('Package download changed native or workflow');
      packages.push({name,zip,...proof});
    }finally{await page.evaluate(()=>{window.fetch=window.__renewOriginalFetch;delete window.__renewOriginalFetch;delete window.__renewDownloadProof;});}
  }
  async function start(){await b('开始本轮续办或停用').click();await f('开始办理说明').fill('本人明确开始这一轮，提前办理仍保留原期限与费用');await submitNative();}
  async function runCycle(row,round,branch){
    nativePath='/api/admin/renewals/'+row.id;await openNative(row);
    if(row.data.pending||row.data.period_no!==round)throw new Error('Fresh explicitly expected native period required');
    await start();row=await native();const cycleId=row.data.pending.id;
    await b('查看本轮核对流程').click();
    if(round===1&&branch==='renew'){
      await page.getByRole('heading',{name:'该轮续期核对流程尚未建立',exact:true}).waitFor();
      if((await get('/api/workflows/admin/templates')).some(row=>row.data.status==='active'&&row.data.definition.code==='B-12-LINKED'))throw new Error('Reference auto-enabled');
      await shot('explicit-template');await b('查看续期参考模板').click();await page.locator('[data-wf="catalog"][data-value="B-12-LINKED"]').click();
      await b('核对并启用').click();await f('核对说明').fill('本人核对具体周期六阶段、原件和非自动决定边界');await f(confirm).check();
      const pending=page.waitForResponse(response=>response.request().method()==='POST'&&response.url().includes('/api/workflows/admin/templates/')&&response.url().endsWith('/action'));
      await page.locator('#wf-template-action button.primary').click();if((await pending).status()!==200)throw new Error('Explicit reference publication refused');await b('建立新版本').waitFor();
      await openNative(row);await b('查看本轮核对流程').click();
    }
    await page.locator('#wf-create').waitFor();const selection='renew:'+row.id+':'+cycleId;
    if(await f('办理对象').inputValue()!==selection)throw new Error('Concrete cycle not preselected');
    if(round===2){
      const options=await f('办理对象').locator('option').allTextContents();
      if(!options.some(text=>text.includes('第1轮'))||!options.some(text=>text.includes('第2轮')))throw new Error('Old/current cycle choices absent');
    }
    await f('本次事项名称').fill('虚构'+(branch==='renew'?'续办':'停用')+'第'+round+'轮全过程核对');await f(synthetic).check();
    let pending=page.waitForResponse(response=>response.request().method()==='POST'&&response.url()===origin+'/api/workflows/admin/cases');
    await b('建立办理记录').click();if((await pending).status()!==200)throw new Error('Cycle workflow creation refused');await b('打开原期限台账').waitFor();
    let flow=(await get('/api/workflows/admin/cases')).find(item=>item.data.binding?.id===row.id&&item.data.binding.cycle_id===cycleId);
    casePath='/api/workflows/admin/cases/'+flow.id;
    await observe('record');await observe('start');
    if(await page.locator('[data-wf="step"][data-value="materials"]').count())throw new Error('Unconfirmed materials offered for observation');
    await source();await upload('虚构准备材料.txt');await b('核对准备材料').click();await e('虚构准备材料.txt').check();await f('材料核对说明').fill('对照本轮准备资料逐项核对，尚未取得实际结果');await submitNative();await back();await observe('materials');
    if(await page.locator('[data-wf="step"][data-value="decision"]').count())throw new Error('Undecided native cycle offered for observation');
    await source();await b('本人决定续办或停用').click();await f('办理决定').selectOption(branch);await f('决定原因').fill('本人核对该轮条件后明确决定，不由模型批准');await submitNative();await back();await observe('decision');
    if(await page.locator('[data-wf="step"][data-value="result"]').count())throw new Error('Decision alone treated as actual result');
    await source();await upload('虚构准备副本.txt');if(round===2)await upload('虚构旧结果副本.txt');
    const filename=branch==='stop'?'虚构停用结果.txt':'虚构续办结果-r'+round+'.txt';await upload(filename);
    await b(branch==='renew'?'登记实际续办结果':'登记实际停用结果').click();
    if(await e('虚构准备副本.txt').count()||round===2&&await e('虚构旧结果副本.txt').count())throw new Error('Same-byte preparation/old result offered as new actual result');
    await e(filename).check();
    if(branch==='renew'){
      await f('新期限开始').fill(round===1?'2026-10-01':'2027-10-01');await f('新期限结束').fill(round===1?'2027-09-30':'2028-09-30');await f('新周期费用（元）').fill(round===1?'1300.00':'1400.00');
      await f('结果凭证编号').fill('TEST-WEB-RESULT-'+round);await f('实际续办结果说明').fill('本人对照本轮独立新凭证登记实际续办、新期限与费用');
    }else{await f('停用结果编号').fill('TEST-WEB-STOP');await f('实际停用结果说明').fill('本人对照独立结果凭证确认服务实际停用');}
    await submitNative();
    if(await b('开始本轮续办或停用').count()||await b('上传材料或结果凭证').count())throw new Error('Closed selected cycle can act on a different native period');
    await page.getByRole('heading',{name:'第 '+round+' 轮（本流程所选周期）',exact:true}).waitFor();
    if(await page.locator('#dialog-body .wf-case-intro .eyebrow').textContent()!=='第 '+round+' 轮 · 该轮已办结')throw new Error('Selected old cycle header shows the latest cycle state');
    await back();await observe('result');await observe('closure');
    await b('检查并结案').click();await f('本次说明或原因').fill('指定周期六阶段已对照原台账和独立实际凭据核对');await f(confirm).check();
    pending=page.waitForResponse(response=>response.request().method()==='POST'&&response.url()===origin+casePath+'/action');await page.locator('#wf-action button.primary').click();if((await pending).status()!==200)throw new Error('Cycle workflow close refused');await b('下载续期流程材料包').waitFor();
    flow=await workflow();if(!flow.business_check.closed_current||flow.data.binding.cycle_id!==cycleId)throw new Error('Pinned cycle closure absent');
    await shot(branch+'-round-'+round);await download(branch+'-round-'+round);
    results.push({native_id:row.id,cycle_id:cycleId,period_no:round,case_id:flow.id,case_version:flow.version,branch,closed_current:true});return await native();
  }
  await page.reload();await b('行政事务 行').waitFor();
  let row=await createNative(prefix+'RENEW','虚构服务续期两轮核对');row=await runCycle(row,1,'renew');
  const first=results[0],oldReceipts=JSON.stringify((await workflow()).data.steps);
  await source();await b('返回列表').click();await page.locator('#dialog-body .record').filter({hasText:row.data.title}).getByRole('button',{name:'查看办理',exact:true}).click();await start();
  const newer=await native(),newCycle=newer.data.pending.id;
  await page.locator('[data-renew-action="workflow"][data-cycle-id="'+first.cycle_id+'"]').click();await b('下载续期流程材料包').waitFor();
  let oldFlow=await workflow();if(!oldFlow.business_check.closed_current||oldFlow.data.binding.cycle_id!==first.cycle_id||JSON.stringify(oldFlow.data.steps)!==oldReceipts)throw new Error('New native cycle overwrote or invalidated old cycle receipt');
  await source();if(await b('核对准备材料').count()||await b('上传材料或结果凭证').count()||await b('开始本轮续办或停用').count())throw new Error('Old source view allowed new-cycle mutations');
  if(await page.locator('#dialog-body .wf-case-intro .eyebrow').textContent()!=='第 1 轮 · 该轮已办结')throw new Error('New pending cycle replaced the old selected cycle header');
  await shot('old-cycle-new-pending');await back();await download('old-cycle-new-pending');
  // Continue the already explicitly started second cycle without restarting it.
  await source();await b('返回列表').click();await page.locator('#dialog-body .record').filter({hasText:row.data.title}).getByRole('button',{name:'查看办理',exact:true}).click();
  if((await native()).data.pending.id!==newCycle)throw new Error('Explicit second native cycle changed');
  // Start was separately tested for the new cycle; the next helper must reuse that cycle.
  const startButton=b('开始本轮续办或停用');
  if(await startButton.count())throw new Error('Already started cycle unexpectedly reset');
  await b('查看本轮核对流程').click();await page.locator('#wf-create').waitFor();
  if(await f('办理对象').inputValue()!=='renew:'+row.id+':'+newCycle)throw new Error('Second cycle inherited old binding');
  await f('本次事项名称').fill('虚构第二轮独立全过程核对');await f(synthetic).check();
  let pending=page.waitForResponse(response=>response.request().method()==='POST'&&response.url()===origin+'/api/workflows/admin/cases');await b('建立办理记录').click();if((await pending).status()!==200)throw new Error('Second-cycle create refused');await b('打开原期限台账').waitFor();
  const second=(await get('/api/workflows/admin/cases')).find(item=>item.data.binding?.cycle_id===newCycle);casePath='/api/workflows/admin/cases/'+second.id;
  await observe('record');await observe('start');await source();await upload('虚构准备材料.txt');await b('核对准备材料').click();await e('虚构准备材料.txt').check();await f('材料核对说明').fill('旧准备资料仍适用，本人本轮重新逐件核对，不冒充新实际结果');await submitNative();await back();await observe('materials');
  await source();await b('本人决定续办或停用').click();await f('办理决定').selectOption('renew');await f('决定原因').fill('本人重新核对第二轮条件后决定续办');await submitNative();await back();await observe('decision');
  await source();await upload('虚构旧结果副本.txt');await upload('虚构续办结果-r2.txt');await b('登记实际续办结果').click();if(await e('虚构旧结果副本.txt').count())throw new Error('Previous actual result copy offered for second cycle');
  await e('虚构续办结果-r2.txt').check();await f('新期限开始').fill('2027-10-01');await f('新期限结束').fill('2028-09-30');await f('新周期费用（元）').fill('1400.00');await f('结果凭证编号').fill('TEST-WEB-RESULT-2');await f('实际续办结果说明').fill('第二轮实际新凭证，与上一轮内容不同');await submitNative();await back();await observe('result');await observe('closure');
  await b('检查并结案').click();await f('本次说明或原因').fill('第二轮独立实际结果和新期限已逐项核对');await f(confirm).check();pending=page.waitForResponse(response=>response.request().method()==='POST'&&response.url()===origin+casePath+'/action');await page.locator('#wf-action button.primary').click();if((await pending).status()!==200)throw new Error('Second cycle close refused');await b('下载续期流程材料包').waitFor();
  results.push({native_id:row.id,cycle_id:newCycle,period_no:2,case_id:second.id,branch:'renew',closed_current:(await workflow()).business_check.closed_current});await download('renew-round-2');
  await page.setViewportSize({width:390,height:844});await b('下载续期流程材料包').scrollIntoViewIfNeeded();
  const layout=await page.evaluate(()=>({body:document.documentElement.scrollWidth,viewport:innerWidth,dialog:document.querySelector('dialog').clientWidth,scroll:document.querySelector('dialog').scrollWidth}));
  if(layout.body>layout.viewport||layout.scroll>layout.dialog+1)throw new Error('390px cycle flow overflow');await shot('narrow');
  for(const key of ['Tab','Shift+Tab']){await page.keyboard.press(key);if(!await page.evaluate(()=>document.querySelector('dialog').contains(document.activeElement)))throw new Error('Dialog focus escaped');}
  await page.keyboard.press('Escape');await page.getByRole('dialog').waitFor({state:'hidden'});await page.setViewportSize({width:1280,height:900});
  row=await createNative(prefix+'STOP','虚构服务停用核对');await runCycle(row,1,'stop');
  if(errors.length||results.some(result=>!result.closed_current))throw new Error('Cycle closure or browser exception failed '+errors.join(';'));
  return {status:'PASS',results,packages,shots,layout,pageErrors:errors,passed:['explicit template publication','native concrete-cycle preselection','six read-only observations','unperformed phase blocked','source/return refresh','preparation copy excluded','legitimate rechecked preparation next cycle','old result copy excluded','old receipts retained after next native cycle','old source cannot mutate new cycle','two independent renewal cycles','stop branch','actual UI ZIP/header bytes','390px no overflow','keyboard dialog focus']};
}
