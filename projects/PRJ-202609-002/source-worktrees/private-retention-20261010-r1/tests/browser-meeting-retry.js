// Actual UI retries retain the command key until an input changes.
async (page) => {
  if(page.url()!=='http://127.0.0.1:18888/')throw new Error('Owned browser required');
  const b=name=>page.getByRole('button',{name,exact:true}),f=name=>page.getByLabel(name,{exact:true}),code='TEST-WEB-MAT-0928-04';
  const existing=await (await page.request.get('http://127.0.0.1:18888/api/admin/meetings')).json();
  if(existing.some(row=>row.data.code===code))throw new Error('Fixture already exists; no reset or overwrite allowed');
  await page.reload();await b('行政事务 行').click();await b('会议决议').click();await b('记录会议').click();
  await f('会议编号').fill(code);await f('会议名称').fill('虚构会议重试核对-04');await f('主持人').fill('虚构主持人');await f('会议议题').fill('只验证失败重试和重复点击，不作真实业务判断');
  await f('我确认这里只填写测试资料，不含真实人员或合同信息。').check();await b('保存会议').click();await page.locator('dialog .wf-case-intro').waitFor();
  const rows=await (await page.request.get('http://127.0.0.1:18888/api/admin/meetings')).json(),row=rows.find(item=>item.data.code===code);
  const path='/api/admin/meetings/'+row.id,read=async()=>(await (await page.request.get('http://127.0.0.1:18888'+path)).json());
  await b('上传会议原件').click();await f('选择原件').setInputFiles('Z:/mingshu/01-研发与技术负责人/项目/PRJ-202609-002/integration/tests/fixtures/meetings/虚构纪要-v1.txt');
  await f('上传说明').fill('仅虚构重试验证的实际文件');await b('保存会议原件').click();await page.locator('dialog .wf-case-intro').waitFor();
  await b('核对并确认纪要').click();await f('确认后的会议纪要').fill('虚构纪要重试：只确认一次并保留原件');await f('核对说明').fill('第一份虚构核对说明');await f('虚构纪要-v1.txt').check();await f('我已核对以上内容，确认记录本次操作。').check();
  const before=JSON.stringify(await read()),requests=[],pattern='**'+path+'/minutes';
  page.on('request',request=>{if(request.method()==='POST'&&request.url().endsWith(path+'/minutes'))requests.push(JSON.parse(request.postData()));});
  await page.route(pattern,route=>route.fulfill({status:409,contentType:'application/json',body:JSON.stringify({detail:'仅虚构测试模拟拒绝，请核对内容后重试。'})}));
  for(let index=0;index<2;index++){
    const refused=page.waitForResponse(r=>r.request().method()==='POST'&&r.url().endsWith(path+'/minutes'));
    await b('确认保存').click();if((await refused).status()!==409)throw new Error('Expected isolated refusal');
    await page.waitForFunction(()=>!document.querySelector('#meet-command button.primary').disabled);
    await page.locator('#dialog-error').filter({hasText:'仅虚构测试模拟拒绝'}).waitFor();
    if(await b('确认保存').isDisabled()||await f('确认后的会议纪要').inputValue()!=='虚构纪要重试：只确认一次并保留原件')throw new Error('Retry lost content or disabled button');
  }
  if(requests.length!==2||requests[0].key!==requests[1].key||JSON.stringify(await read())!==before)throw new Error('Unchanged retry/key or refusal state wrong');
  await f('核对说明').fill('修改后的虚构核对说明，须使用新的操作编号');await page.unroute(pattern);
  const response=page.waitForResponse(r=>r.request().method()==='POST'&&r.url().endsWith(path+'/minutes'));
  await b('确认保存').click({clickCount:2});if((await response).status()!==200)throw new Error('Actual retry refused');await page.locator('dialog .wf-case-intro').waitFor();
  const saved=await read();
  if(requests.length!==3||requests[2].key===requests[1].key||saved.data.minutes_history.length!==1||saved.version!==3||await page.locator('#dialog-error').textContent())throw new Error('Changed input/double click/clear-error behavior wrong');
  const screenshot='output/playwright/meeting-retry-'+Date.now()+'.png';await page.screenshot({path:screenshot});
  await b('返回会议列表').click();await page.locator('#dialog-body .record').filter({hasText:'虚构会议原件核对-02'}).getByRole('button',{name:'查看办理',exact:true}).click();
  return {status:'PASS',id:saved.id,version:saved.version,screenshot,unchangedRetrySameKey:true,changedInputNewKey:true,doubleClickWrites:1,refusalNoMutation:true};
}
