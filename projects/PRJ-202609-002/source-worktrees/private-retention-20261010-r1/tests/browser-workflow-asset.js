// Real browser asset selection/loan/return. Requires fictional active employees from onboarding journey.
async (page) => {
  if(page.url()!=='http://127.0.0.1:8874/')throw new Error('Dedicated instance required');
  const errors=[];page.on('pageerror',e=>errors.push(e.message));
  const b=name=>page.getByRole('button',{name,exact:true});
  const f=name=>page.getByLabel(name,{exact:true});
  const confirm=()=>f('我已核对以上内容，确认记录本次操作。').check();
  const hidden=()=>page.getByRole('dialog').waitFor({state:'hidden'});
  const success=()=>page.locator('.wf-case-intro').waitFor();
  if(await page.locator('#login:not([hidden])').count()){
    await f('账户密码').fill('Synthetic-Test-2026!');await b('登录工作台').click();
  }
  const uid=String(Date.now()),title='测试浏览器资产'+uid,code='TEST-UI-'+uid;
  await b('行政事务 行').click();await page.locator('button[data-new="admin"]').first().click();
  await page.locator('#admin-form [name="category"]').selectOption('asset');
  await f('事项名称').fill(title);await f('事项编号').fill(code);
  await f('我确认这里只填写测试资料，不含真实人员或合同信息。').check();await b('保存申请').click();await hidden();
  for(const name of ['确认批准','登记验收入库']){
    await page.locator('.record').filter({hasText:title}).getByRole('button',{name:'查看办理',exact:true}).click();
    await b(name).click();await page.locator('#action-form [name="note"]').fill('虚构资产验收通过');await confirm();
    await page.locator('#action-form button.primary').click();await hidden();
  }
  async function starter(name){
    await b('流程办理 办').click();await page.locator('#wf-domain').selectOption('admin');await b('流程模板').click();
    await page.locator('article.record').filter({hasText:name}).getByRole('button',{name:'建立草稿',exact:true}).click();
    await b('核对并启用').click();await f('核对说明').fill('测试资产领还的原件与台账一致');await confirm();
    await page.locator('#wf-template-action button.primary').click();await page.locator('#dialog-body > .eyebrow').filter({hasText:'已启用'}).waitFor();
    await b('关闭详情').click();await hidden();
    await b('新建办理').click();await page.locator('#wf-case-template').selectOption({label:name+' · 第 1 版'});
    await f('办理对象').selectOption({label:title+' · '+code+' · '+(name.includes('领用')?'可领用':'领用中')});
    await f('本次事项名称').fill(name+'-'+uid);
  }
  async function createAndHandle(){
    await f('我确认这里只填写测试资料，不含真实人员或合同信息。').check();await b('建立办理记录').click();await success();
    await b('上传原件').click();await f('选择原件').setInputFiles('D:/CodexRuntime/function-agents-integration/output/playwright/evidence-input.txt');
    await f('上传或替换原因').fill('测试资产交接凭据');await confirm();await b('保存原件并检查').click();await success();
    for(const label of ['记录本步完成','核对并更新台账']){
      await b(label).click();await f('本次说明或原因').fill('确认虚构资产交接已核对');
      await f('办理结果依据（人工核对记录）').fill('已核对本次虚构资产交接凭据');await confirm();
      await b(label==='记录本步完成'?label:'确认并更新台账').click();await success();
    }
    await b('检查并结案').click();await f('本次说明或原因').fill('测试资产办理材料和结果一致');await confirm();
    await page.locator('#wf-action button.primary').click();await success();await b('关闭详情').click();await hidden();
  }
  await starter('资产领用与台账联动');
  const employee=f('领用员工记录编号');await employee.selectOption({index:1});
  const selected=await employee.locator('option:checked').innerText();
  if(!selected.includes('测试浏览器入职'))throw new Error('Employee chooser is not human-readable');
  await createAndHandle();await b('行政事务 行').click();
  await page.locator('.record').filter({hasText:title}).getByText('领用中',{exact:true}).waitFor();
  await starter('资产归还与台账联动');await createAndHandle();await b('行政事务 行').click();
  await page.locator('.record').filter({hasText:title}).getByText('可领用',{exact:true}).waitFor();
  await page.screenshot({path:'output/playwright/evidence-asset-return.png'});
  if(errors.length)throw new Error(errors.join(';'));
  return {status:'PASS',title,selected_employee:selected,scope:'visible employee chooser, receipt upload, actual asset loan and return via SOP; no direct API test writes',errors};
}
