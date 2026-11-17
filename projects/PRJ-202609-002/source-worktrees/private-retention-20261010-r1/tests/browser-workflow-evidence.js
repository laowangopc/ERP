// Playwright CLI run-code: visible UI only, dedicated synthetic instance.
async (page) => {
  if(page.url()!=='http://127.0.0.1:8874/')throw new Error('Dedicated test instance required');
  const errors=[],passed=[];page.on('pageerror',e=>errors.push(e.message));
  const b=name=>page.getByRole('button',{name,exact:true});
  const f=name=>page.getByLabel(name,{exact:true});
  const confirm=()=>f('我已核对以上内容，确认记录本次操作。').check();
  const success=()=>page.locator('.wf-case-intro').waitFor();
  const uid=String(Date.now()), person='测试浏览器入职'+uid,caseTitle='测试原件与台账联动'+uid;
  await page.reload();await b('人力事项 人').click();await b('新增员工').click();
  await f('姓名').fill(person);await f('员工编号').fill('TEST-EV-'+uid);await f('岗位').fill('测试内勤');
  await f('入职日期').fill('2026-09-20');await f('试用期结束').fill('2026-12-20');
  await f('我确认这里只填写测试资料，不含真实人员或合同信息。').check();
  await b('建立入职清单').click();await page.getByRole('dialog').waitFor({state:'hidden'});
  await b('流程办理 办').click();await page.locator('#wf-domain').selectOption('people');await b('流程模板').click();
  const starter=page.locator('article.record').filter({hasText:'员工入职与台账联动'});
  if(await starter.getByRole('button',{name:'建立草稿',exact:true}).count()){
    await starter.getByRole('button',{name:'建立草稿',exact:true}).click();
    await b('修改草稿').click();
  }else{
    await starter.getByRole('button',{name:'查看模板',exact:true}).first().click();
    await b('建立新版本').click();
  }
    await page.locator('[name="mk-0"]').selectOption('file');
    if(await page.locator('[name="sa-3"]').inputValue()!=='people.activate')throw new Error('Action editor lost domain action');
    await b('保存草稿').click();await b('核对并启用').click();
    await f('核对说明').fill('隔离浏览器测试，核对附件和人事台账更新');await confirm();
    await page.locator('#wf-template-action').getByRole('button',{name:'核对并启用',exact:true}).click();
    await page.locator('#dialog-body > .eyebrow').filter({hasText:'已启用'}).waitFor();
    await b('关闭详情').click();
    await page.getByRole('dialog').waitFor({state:'hidden'});
  passed.push('create employee and edit/enable actionable onboarding template');
  await b('新建办理').click();
  await f('办理对象').selectOption({label:person+' · TEST-EV-'+uid+' · 入职办理中'});
  await f('本次事项名称').fill(caseTitle);await f('我确认这里只填写测试资料，不含真实人员或合同信息。').check();
  await b('建立办理记录').click();await success();
  if(await b('核对并更新台账').count())throw new Error('Missing evidence did not block execution');
  for(let i=0;i<3;i++){
    await b('上传原件').first().click();
    await f('选择原件').setInputFiles('D:/CodexRuntime/function-agents-integration/output/playwright/evidence-input.txt');
    await f('上传或替换原因').fill('补充已人工核对的虚构凭据');await confirm();
    await b('保存原件并检查').click();await success();
  }
  const downloadPromise=page.waitForEvent('download');await page.getByRole('link',{name:'下载核对原件',exact:true}).first().click();
  const original=await downloadPromise;await original.saveAs('output/playwright/evidence-original.txt');
  passed.push('missing evidence blocks; upload three originals and download actual retained bytes');
  await page.setViewportSize({width:1366,height:950});await page.screenshot({path:'output/playwright/evidence-desktop.png'});
  await page.setViewportSize({width:390,height:844});
  const overflow=await page.evaluate(()=>({body:document.documentElement.scrollWidth>innerWidth,dialog:document.querySelector('dialog').scrollWidth>document.querySelector('dialog').clientWidth+1}));
  if(overflow.body||overflow.dialog)throw new Error('Mobile overflow '+JSON.stringify(overflow));
  await page.screenshot({path:'output/playwright/evidence-mobile.png'});
  await page.setViewportSize({width:1366,height:950});
  for(let i=0;i<4;i++){
    await b('核对并更新台账').click();
    await f('本次说明或原因').fill('已核对虚构原件，确认更新对应人事事项');
    await f('办理结果依据（人工核对记录）').fill('测试凭据齐全，无真实人员或外部操作');await confirm();
    await b('确认并更新台账').click();await success();
  }
  if(await page.getByText('台账已更新',{exact:true}).count()!==4)throw new Error('Business result receipts absent');
  await b('检查并结案').click();await f('本次说明或原因').fill('测试原件与员工在职记录一致');await confirm();
  await page.locator('#wf-action').getByRole('button',{name:'检查并结案',exact:true}).click();await success();
  const exportPromise=page.waitForEvent('download');await b('导出本次记录').click();
  const exported=await exportPromise;await exported.saveAs('output/playwright/evidence-case-export.json');
  await b('关闭详情').click();await b('人力事项 人').click();
  const employee=page.locator('.record').filter({hasText:person});
  await employee.getByText('在职',{exact:true}).waitFor();
  passed.push('four confirmed actions update existing employee, case closes, attachments exported, business view refreshed');
  await page.reload();await b('人力事项 人').click();await employee.getByText('在职',{exact:true}).waitFor();
  passed.push('reload retains actual employee status');
  if(errors.length)throw new Error(errors.join(';'));
  return {status:'PASS',person,caseTitle,passed,errors,scope:'synthetic employee; no external accounts or production mutations'};
}
