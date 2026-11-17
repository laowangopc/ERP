// Real browser UI writes on the owned fixture; API GETs are proof only.
async (page) => {
  const origin='http://127.0.0.1:18889',code='TEST-WEB-SOP-0928-01',title='虚构会议全过程核对-01';
  if(page.url()!==origin+'/')throw new Error('Owned loopback tab required');
  const errors=[],b=name=>page.getByRole('button',{name,exact:true}),f=name=>page.getByLabel(name,{exact:true});
  page.on('pageerror',e=>errors.push(e.message));
  const get=async path=>{const response=await page.request.get(origin+path);if(!response.ok())throw new Error('Proof GET failed '+response.status());return response.json();};
  const confirm='我已核对以上内容，确认记录本次操作。';
  const stamp=Date.now(),folder='output/playwright/';
  const shots=[];
  const shot=async name=>{const path=folder+'meeting-sop-'+name+'-'+stamp+'.png';await page.screenshot({path});shots.push(path);};
  await page.reload();await b('行政事务 行').waitFor();
  let native=(await get('/api/admin/meetings')).find(row=>row.data.code===code),response;
  const setupResumed=!!native;
  if(native&&(native.data.title!==title||native.data.status!=='draft'||native.data.originals.length
       ||(await get('/api/workflows/admin/cases')).some(row=>row.data.binding?.id===native.id)))throw new Error('Only untouched setup may resume; no reset or overwrite');
  if(!native){
  await b('行政事务 行').click();await b('会议决议').click();await b('记录会议').click();
  await f('会议编号').fill(code);await f('会议名称').fill(title);await f('主持人').fill('虚构主持人');
  await f('会议议题').fill('逐阶段核对决议与实际结果，不以流程确认代替实际办理');
  await f('我确认这里只填写测试资料，不含真实人员或合同信息。').check();
  response=page.waitForResponse(r=>r.request().method()==='POST'&&r.url()===origin+'/api/admin/meetings');
  await b('保存会议').click();if((await response).status()!==200)throw new Error('Meeting create refused');
  await b('查看相关会议流程').waitFor();
  native=(await get('/api/admin/meetings')).find(row=>row.data.code===code);
  } else {
    await b('行政事务 行').click();await b('会议决议').click();
    await page.locator('#dialog-body .record').filter({hasText:title}).getByRole('button',{name:'查看办理',exact:true}).click();
  }
  const nativePath='/api/admin/meetings/'+native.id;
  const readNative=()=>get(nativePath);
  const enabled=(await get('/api/workflows/admin/templates')).filter(row=>row.data.status==='active'&&row.data.definition.code==='B-13-LINKED');
  if(enabled.length>1||enabled.length&&!setupResumed)throw new Error('Unexpected previously enabled template');
  if(!enabled.length){
  await b('查看相关会议流程').click();
  await page.getByRole('heading',{name:'会议核对流程尚未建立',exact:true}).waitFor();
  if((await get('/api/workflows/admin/templates')).some(row=>row.data.status==='active'&&row.data.definition.code==='B-13-LINKED'))throw new Error('Template auto-enabled');
  await shot('reference-required');await b('查看会议参考模板').click();
  await page.locator('[data-wf="catalog"][data-value="B-13-LINKED"]').click();
  await b('核对并启用').click();await f('核对说明').fill('本人核对六阶段、原会议来源及流程不重复办理边界');await f(confirm).check();
  response=page.waitForResponse(r=>r.request().method()==='POST'&&r.url().includes('/api/workflows/admin/templates/')&&r.url().endsWith('/action'));
  await page.locator('#wf-template-action button.primary').click();if((await response).status()!==200)throw new Error('Explicit template publish refused');
  await b('建立新版本').waitFor();
  await b('关闭详情').click();await b('行政事务 行').click();await b('会议决议').click();
  await page.locator('#dialog-body .record').filter({hasText:title}).getByRole('button',{name:'查看办理',exact:true}).click();
  }
  await b('查看相关会议流程').click();await page.locator('#wf-create').waitFor();
  if(await f('办理对象').inputValue()!==native.id)throw new Error('Actual native meeting not preselected');
  await f('本次事项名称').fill('虚构会议 SOP 六阶段核对');await f('我确认这里只填写测试资料，不含真实人员或合同信息。').check();
  response=page.waitForResponse(r=>r.request().method()==='POST'&&r.url()===origin+'/api/workflows/admin/cases');
  await b('建立办理记录').click();if((await response).status()!==200)throw new Error('SOP creation refused');
  await b('打开原会议办理').waitFor();
  const initial=(await get('/api/workflows/admin/cases')).find(row=>row.data.binding?.id===native.id),casePath='/api/workflows/admin/cases/'+initial.id;
  const readCase=()=>get(casePath);
  async function submitNative(){
    await f(confirm).check();const pending=page.waitForResponse(r=>r.request().method()==='POST'&&r.url().startsWith(origin+nativePath));
    await b('确认保存').click();if((await pending).status()!==200)throw new Error('Native operation refused');await b('返回流程并刷新').waitFor();
  }
  async function upload(filename){
    await b('上传会议原件').click();await f('选择原件').setInputFiles('Z:/mingshu/01-研发与技术负责人/项目/PRJ-202609-002/integration/tests/fixtures/meetings/'+filename);
    await f('上传说明').fill('仅虚构资料，保存本版纪要或本轮结果用于逐阶段核对');
    const pending=page.waitForResponse(r=>r.request().method()==='POST'&&r.url()===origin+nativePath+'/originals');
    await b('保存会议原件').click();if((await pending).status()!==200)throw new Error('Actual upload failed');await b('返回流程并刷新').waitFor();
  }
  async function observe(key){
    const before=JSON.stringify(await readNative());await page.locator('[data-wf="step"][data-value="'+key+'"]').click();
    await f('本次说明或原因').fill('本人对照原会议逐项核对 '+key+' 阶段');await f('办理结果依据（人工核对记录）').fill('虚构原会议台账与实际原件，流程只读核对不重复办理');await f(confirm).check();
    const pending=page.waitForResponse(r=>r.request().method()==='POST'&&r.url()===origin+casePath+'/action');
    await b('确认已核对').click();if((await pending).status()!==200)throw new Error('Observation refused '+key);await b('打开原会议办理').waitFor();
    const saved=await readCase();if(saved.data.steps[key].status!=='done'||!saved.data.steps[key].result.business.observational)throw new Error('Observation receipt absent');
    if(JSON.stringify(await readNative())!==before)throw new Error('SOP observation changed native business');
  }
  async function source(){await b('打开原会议办理').click();await b('返回流程并刷新').waitFor();}
  async function back(){await b('返回流程并刷新').click();await b('打开原会议办理').waitFor();}
  async function close(){
    await b('检查并结案').click();await f('本次说明或原因').fill('六阶段已对照原会议实际办理结果与原件核对');await f(confirm).check();
    const pending=page.waitForResponse(r=>r.request().method()==='POST'&&r.url()===origin+casePath+'/action');
    await page.locator('#wf-action button.primary').click();if((await pending).status()!==200)throw new Error('Close refused');await b('下载会议流程材料包').waitFor();
  }
  await observe('record');
  if(await page.locator('[data-wf="step"][data-value="minutes"]').count())throw new Error('Missing minutes allowed');await shot('missing-minutes');
  await source();await upload('虚构纪要-v1.txt');await b('核对并确认纪要').click();
  await f('确认后的会议纪要').fill('虚构第一版纪要：逐项责任与期限、独立结果原件验收。');await f('核对说明').fill('对照实际虚构纪要原件核对');await f('虚构纪要-v1.txt').check();await submitNative();
  await back();await observe('minutes');
  if(await page.locator('[data-wf="step"][data-value="decisions"]').count())throw new Error('Empty decisions allowed');
  await source();await b('新增决议').click();await f('决议事项').fill('虚构交付结果逐项核对');await f('负责人').fill('虚构办理人');await f('验收标准').fill('独立的本轮结果原件符合纪要标准');await f('拆分说明').fill('本人核对决议、负责人和期限后拆分');await submitNative();
  await back();await observe('decisions');await source();await b('登记本轮进展').click();await f('本次进展').fill('第一轮实际结果已准备，等待本人逐项核对');await submitNative();
  await back();await observe('progress');
  if(await page.locator('[data-wf="step"][data-value="acceptance"]').count())throw new Error('No acceptance allowed');
  await source();await upload('虚构结果-r1.txt');await b('核对并验收').click();await f('验收结果').fill('第一轮独立结果符合纪要要求');await f('核对依据或记录编号').fill('虚构结果-r1 本轮实际文件');await f('虚构结果-r1.txt').check();await submitNative();
  await back();await observe('acceptance');await source();await b('确认归档').click();await f('归档说明').fill('逐项核对第一版纪要、本轮进展与独立结果原件');await submitNative();await back();await observe('archive');await close();await shot('closed');
  const closed=await readCase(),firstHistory=JSON.stringify(closed.data.steps.progress.result);
  if(!closed.business_check.closed_current)throw new Error('First closed_current absent');
  await source();await b('重新打开').click();await f('重新打开的原因').fill('发现结果需本轮重新核对，明确保留旧验收与归档');await submitNative();await back();
  let changed=await readCase();
  if(changed.business_check.closed_current||JSON.stringify(changed.business_check.stale_steps)!==JSON.stringify(['acceptance','archive','progress']))throw new Error('Source reopen invalidated wrong stages');
  if(JSON.stringify(changed.data.steps.progress.result)!==firstHistory)throw new Error('Projection overwrote old receipt');
  if(await b('下载会议流程材料包').count())throw new Error('Stale case can download');await shot('source-reopened');
  await b('重新打开办理').click();await f('本次说明或原因').fill('原决议已明确重开，返回重新核对受影响阶段');await f(confirm).check();
  response=page.waitForResponse(r=>r.request().method()==='POST'&&r.url()===origin+casePath+'/action');await page.locator('#wf-action button.primary').click();if((await response).status()!==200)throw new Error('Case reopen refused');await b('打开原会议办理').waitFor();
  await page.locator('[data-wf="reopen-step"][data-value="progress"]').click();await f('本次说明或原因').fill('保留此前结果，将本轮进展及依赖的验收归档退回核对');await f(confirm).check();
  response=page.waitForResponse(r=>r.request().method()==='POST'&&r.url()===origin+casePath+'/action');await page.locator('#wf-action button.primary').click();if((await response).status()!==200)throw new Error('Dependent stages reopen refused');await b('打开原会议办理').waitFor();
  changed=await readCase();if(changed.data.steps.progress.history.length!==1||JSON.stringify(changed.data.steps.progress.history[0].result)!==firstHistory)throw new Error('Old receipt not retained');
  await source();if(await b('核对并验收').count())throw new Error('Old progress reused in new round');
  await b('登记本轮进展').click();await f('本次进展').fill('第二轮重新办理，已准备不同的本轮结果');await submitNative();await back();await observe('progress');
  await source();await upload('虚构结果-r3.txt');await b('核对并验收').click();
  if(await f('虚构结果-r1.txt').count())throw new Error('Old result offered for new round');await f('验收结果').fill('第二轮新结果逐项符合纪要');await f('核对依据或记录编号').fill('虚构结果-r3 本轮新材料');await f('虚构结果-r3.txt').check();await submitNative();await back();await observe('acceptance');
  await source();await b('确认归档').click();await f('归档说明').fill('保留旧轮历史，核对第二轮新结果后重新归档');await submitNative();await back();await observe('archive');await close();
  const final=await readCase();if(!final.business_check.closed_current||final.data.steps.progress.history.length!==1)throw new Error('Reclosed chain not current');
  await page.setViewportSize({width:390,height:844});await b('下载会议流程材料包').scrollIntoViewIfNeeded();
  const layout=await page.evaluate(()=>({body:document.documentElement.scrollWidth,viewport:innerWidth,dialog:document.querySelector('dialog').clientWidth,scroll:document.querySelector('dialog').scrollWidth}));
  if(layout.body>layout.viewport||layout.scroll>layout.dialog+1)throw new Error('390px meeting SOP overflow');await shot('narrow');
  for(const key of ['Tab','Shift+Tab']){await page.keyboard.press(key);if(!await page.evaluate(()=>document.querySelector('dialog').contains(document.activeElement)))throw new Error('Focus escaped dialog');}
  await page.keyboard.press('Escape');await page.getByRole('dialog').waitFor({state:'hidden'});await page.setViewportSize({width:1280,height:900});
  await b('行政事务 行').click();await b('会议决议').click();await page.locator('#dialog-body .record').filter({hasText:title}).getByRole('button',{name:'查看办理',exact:true}).click();await b('查看相关会议流程').click();await b('下载会议流程材料包').waitFor();await shot('reclosed');
  if(errors.length)throw new Error('Page errors '+errors.join(';'));
  return {status:'PASS',setupResumed,meeting_id:native.id,case_id:initial.id,meeting_version:(await readNative()).version,case_version:final.version,shots,layout,
    stages:6,round:2,closed_current:final.business_check.closed_current,retained_progress_receipts:final.data.steps.progress.history.length,
    passed:['no automatic template publish','actual meeting preselection','missing native stage blocked','six read-only observations','native return refresh','current close','source reopen marks only dependent stages','old receipts retained','explicit step reopen','new-round progress and result','390px no overflow','keyboard dialog focus','native to related case'],pageErrors:errors};
}
