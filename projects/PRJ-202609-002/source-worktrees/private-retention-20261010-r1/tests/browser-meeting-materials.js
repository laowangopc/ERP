// Actual private-browser actions; GETs only for proof, never API business writes.
async (page) => {
  if(page.url()!=='http://127.0.0.1:18888/')throw new Error('Owned loopback tab required');
  const errors=[],writes=[],b=name=>page.getByRole('button',{name,exact:true}),f=name=>page.getByLabel(name,{exact:true});
  page.on('pageerror',e=>errors.push(e.message));
  page.on('request',r=>{if(r.method()==='POST'&&r.url().includes('/api/admin/meetings/'))writes.push({url:r.url(),body:r.postData()});});
  await page.reload();await b('行政事务 行').waitFor();
  const code='TEST-WEB-MAT-0928-02',title='虚构会议原件核对-02';
  const existing=await (await page.request.get('http://127.0.0.1:18888/api/admin/meetings')).json();
  if(existing.some(item=>item.data.code===code))throw new Error('Fixture already exists; no reset or overwrite allowed');
  await b('行政事务 行').click();await b('会议决议').click();await b('记录会议').click();
  await f('会议编号').fill(code);await f('会议名称').fill(title);await f('主持人').fill('虚构主持人');
  await f('会议议题').fill('核对交付结果、修订纪要并跟进本轮实际结果');
  await f('我确认这里只填写测试资料，不含真实人员或合同信息。').check();await b('保存会议').click();
  await page.locator('dialog .wf-case-intro').waitFor();await b('关闭详情').click();
  async function openMeeting(){
    await b('行政事务 行').click();await b('会议决议').click();
    await page.locator('#dialog-body .record').filter({hasText:title}).getByRole('button',{name:'查看办理',exact:true}).click();
    await page.locator('dialog .wf-case-intro').waitFor();
  }
  await openMeeting();
  const records=await (await page.request.get('http://127.0.0.1:18888/api/admin/meetings')).json();
  const initial=records.find(item=>item.data.code===code);
  if(!initial||initial.data.status!=='draft'||initial.data.originals.length)throw new Error('Fresh explicitly created draft required; no automatic reset');
  const path='/api/admin/meetings/'+initial.id;
  const read=async()=>{const r=await page.request.get('http://127.0.0.1:18888'+path);if(!r.ok())throw new Error('Read proof failed');return r.json();};
  const waitMain=()=>page.locator('dialog .wf-case-intro').waitFor();
  async function submit(){
    await f('我已核对以上内容，确认记录本次操作。').check();
    const response=page.waitForResponse(r=>r.request().method()==='POST'&&r.url().includes(path));
    await b('确认保存').click();const result=await response;
    if(result.status()!==200)throw new Error('Browser write refused '+result.status());
    await waitMain();
  }
  async function upload(name,restores=false){
    await b('上传会议原件').click();
    await f('选择原件').setInputFiles('Z:/mingshu/01-研发与技术负责人/项目/PRJ-202609-002/integration/tests/fixtures/meetings/'+name);
    await f('上传说明').fill('仅虚构浏览器测试，逐项核对本轮实际文件');
    const response=page.waitForResponse(r=>r.request().method()==='POST'&&r.url().endsWith(path+'/originals'));
    await b('保存会议原件').click();if((await response).status()!==200)throw new Error('Actual file upload failed');
    if(restores)await page.locator('#meet-command').waitFor();else await waitMain();
  }
  await b('核对并确认纪要').click();
  const minutes='虚构第一版纪要：核对本轮交付结果，负责人逐项确认。';
  await f('确认后的会议纪要').fill(minutes);await f('核对说明').fill('对照第一版虚构实际纪要');
  await f('我已核对以上内容，确认记录本次操作。').check();
  const before=JSON.stringify(await read()),count=writes.length;
  await b('确认保存').click();
  await page.locator('#dialog-error').filter({hasText:'请至少选择一件本轮实际原件'}).waitFor();
  if(writes.length!==count||JSON.stringify(await read())!==before)throw new Error('Missing-source UI changed record');
  await upload('虚构纪要-v1.txt',true);
  if(await f('确认后的会议纪要').inputValue()!==minutes||await f('核对说明').inputValue()!=='对照第一版虚构实际纪要')throw new Error('Upload lost unsaved draft');
  if(await f('我已核对以上内容，确认记录本次操作。').isChecked())throw new Error('Confirmation copied after source change');
  await f('虚构纪要-v1.txt').check();await submit();
  let saved=await read();if(saved.data.minutes.revision!==1||saved.data.minutes_history.length!==1)throw new Error('First revision missing');

  // Populate actual durable in-app reminders through the normal UI before closure.
  await b('关闭详情').click();await b('提醒与跟进').click();await f('提醒所属职能').selectOption('admin');await b('检查更新').click();
  await page.locator('.rem-record').filter({hasText:'虚构会议原件核对'}).first().waitFor();await openMeeting();
  await b('新增决议').click();await f('决议事项').fill('虚构交付结果验收');await f('负责人').fill('虚构办理人');
  await f('验收标准').fill('实际结果材料与本版纪要要求逐项一致');await f('拆分说明').fill('本人核对虚构会议决议后拆分');await submit();
  if(await b('核对并验收').count())throw new Error('Acceptance available before progress');
  await b('登记本轮进展').click();await f('本次进展').fill('第一轮已取得实际结果，等待逐项核对');await submit();
  await upload('虚构结果-r1.txt');
  await b('核对并验收').click();
  if(await f('虚构纪要-v1.txt').count())throw new Error('Minutes offered as result');
  await f('验收结果').fill('第一轮交付结果符合虚构标准');await f('核对依据或记录编号').fill('虚构结果-r1 第一项');await f('虚构结果-r1.txt').check();await submit();
  saved=await read();const firstReceipt=JSON.stringify(saved.data.decisions[0].accepted);
  await b('更正纪要').click();await page.getByRole('heading',{name:'更正前先核对已验收决议',exact:true}).waitFor();
  if(await page.locator('#meet-command').count())throw new Error('Accepted result silently revoked');
  await b('重新打开').click();await f('重新打开的原因').fill('虚构纪要新增核对要求，明确重开并保留第一轮验收');await submit();
  saved=await read();if(saved.data.decisions[0].evidence_round!==2||saved.data.decisions[0].accepted!==null)throw new Error('Reopen round missing');
  if(await b('核对并验收').count())throw new Error('Old progress counted as new round');
  await upload('虚构纪要-v2.txt');
  await b('更正纪要').click();await f('确认后的会议纪要').fill('虚构第二版纪要：新增逐项复核要求，重新核对结果。');
  await f('核对说明').fill('明确修订纪要并保留旧版及第一轮结果');
  if(await f('虚构纪要-v1.txt').count()||await f('虚构结果-r1.txt').count())throw new Error('Old minute/result offered as revision source');
  await f('虚构纪要-v2.txt').check();await submit();
  saved=await read();const current=saved.data.decisions[0];
  if(saved.data.minutes.revision!==2||saved.data.minutes_history.length!==2||current.evidence_round!==3||current.minutes_revision!==2)throw new Error('Revision context not advanced');
  if(JSON.stringify(current.history.find(item=>item.action==='decision-accepted'))!==firstReceipt)throw new Error('Old receipt overwritten');
  if(await b('核对并验收').count())throw new Error('Revision reused old progress');
  await b('登记本轮进展').click();await f('本次进展').fill('第二版纪要下第三轮已取得新结果，等待人工核对');await submit();
  await b('核对并验收').click();
  if(await page.locator('[name="originals"]').count())throw new Error('Old files offered as fresh-round result');
  await f('验收结果').fill('本版纪要下新结果已逐项核对');await f('核对依据或记录编号').fill('虚构结果-r3 本轮逐项复核');
  await upload('虚构结果-r3.txt',true);
  if(await f('验收结果').inputValue()!=='本版纪要下新结果已逐项核对'||await f('我已核对以上内容，确认记录本次操作。').isChecked())throw new Error('Result draft/confirmation preservation wrong');
  await f('虚构结果-r3.txt').check();await submit();
  await b('确认归档').click();await f('归档说明').fill('逐项核对两版纪要、历轮结果和实际原件后归档');await submit();
  saved=await read();
  if(saved.data.status!=='archived'||saved.data.originals.length!==4||saved.data.minutes_history.length!==2||saved.data.decisions[0].accepted.evidence_round!==3)throw new Error('Archive did not retain complete tested chain');
  await b('下载会议材料 ZIP').waitFor();
  const screenshot='output/playwright/meeting-chain-'+Date.now()+'.png';await page.screenshot({path:screenshot});
  if(errors.length)throw new Error('Page JavaScript errors: '+errors.join(';'));
  return {status:'PASS',id:saved.id,version:saved.version,minutes:2,round:3,originals:4,screenshot,
    passed:['missing source no mutation','upload retains draft not approval','actual originals','native cached reminder','separate result','accepted amendment blocked','explicit reopen','revision retained','new-round progress required','new result required','archive'],pageErrors:errors};
}
