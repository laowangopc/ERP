// Create a pending case using the UI, then leave the app so only the server scanner runs.
async (page) => {
  if(page.url()!=='http://127.0.0.1:8874/')throw new Error('Dedicated instance required');
  const b=name=>page.getByRole('button',{name,exact:true}),f=name=>page.getByLabel(name,{exact:true});
  await page.setViewportSize({width:1366,height:950});await page.reload();
  await b('流程办理 办').click();await b('新建办理').click();
  const title='测试后台提醒'+Date.now();
  await f('本次事项名称').fill(title);
  await f('我确认这里只填写测试资料，不含真实人员或合同信息。').check();
  await b('建立办理记录').click();await page.locator('.wf-case-intro').waitFor();
  await page.goto('about:blank');
  return {title,leftApp:true,refreshApiCalled:false};
}
