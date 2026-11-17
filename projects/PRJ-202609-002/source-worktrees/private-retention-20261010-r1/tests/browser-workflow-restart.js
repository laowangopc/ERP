// Run only after stopping/restarting the dedicated synthetic SOP server.
async (page) => {
  if(page.url()!=='http://127.0.0.1:8874/')throw new Error('Dedicated SOP test instance required');
  await page.getByLabel('账户密码',{exact:true}).fill('Synthetic-Test-2026!');
  await page.getByRole('button',{name:'登录工作台',exact:true}).click();
  await page.getByRole('button',{name:'流程办理 办',exact:true}).click();
  const row=page.locator('article.record').filter({hasText:'测试浏览器采购闭环-'}).first();
  await row.getByRole('button',{name:'查看办理',exact:true}).click();
  const dialog=page.getByRole('dialog');
  await dialog.locator('.wf-case-intro').waitFor();
  const text=await dialog.innerText();
  if(!text.includes('244.00')||!text.includes('退回重新办理')||!text.includes('已处理 0 / 6 步'))throw new Error('Restart lost workflow history or invalidation state');
  await page.getByRole('button',{name:'关闭详情',exact:true}).click();
  await page.getByRole('button',{name:'流程模板',exact:true}).click();
  const drafts=page.locator('article.record').filter({hasText:'第 2 版'});
  if(await drafts.count()<1)throw new Error('Template revision missing after restart');
  return {status:'PASS',checks:['fresh login after process restart','material correction preserved','return and invalidation history preserved','template revisions preserved']};
}
