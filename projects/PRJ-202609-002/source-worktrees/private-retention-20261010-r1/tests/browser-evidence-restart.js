// Run after stopping/restarting the exact dedicated synthetic instance.
async (page) => {
  if(page.url()!=='http://127.0.0.1:8874/')throw new Error('Dedicated instance required');
  await page.reload();
  const b=name=>page.getByRole('button',{name,exact:true});
  await page.locator('#login:not([hidden]),#workspace:not([hidden])').first().waitFor();
  if(await page.locator('#login:not([hidden])').count()){
    await page.getByLabel('账户密码',{exact:true}).fill('Synthetic-Test-2026!');await b('登录工作台').click();
  }
  await b('人力事项 人').click();
  await page.locator('.record').filter({hasText:'测试浏览器入职1789920435337'}).getByText('在职',{exact:true}).waitFor();
  await b('流程办理 办').click();await page.locator('#wf-domain').selectOption('people');
  await page.locator('#wf-filter').selectOption('all');
  await page.locator('article.record').filter({hasText:'测试原件与台账联动1789920435337'}).getByRole('button',{name:'查看办理',exact:true}).click();
  await page.getByRole('dialog').getByText('已结案',{exact:true}).waitFor();
  if(await page.getByText('台账已更新',{exact:true}).count()!==4)throw new Error('Lost business receipts');
  if(await page.getByRole('link',{name:'下载核对原件',exact:true}).count()!==3)throw new Error('Lost original references');
  const pending=page.waitForEvent('download');await page.getByRole('link',{name:'下载核对原件',exact:true}).first().click();
  await (await pending).saveAs('output/playwright/evidence-restart-original.txt');
  await page.keyboard.press('Tab');
  if(!await page.evaluate(()=>document.querySelector('dialog').contains(document.activeElement)))throw new Error('Modal focus escaped');
  await page.keyboard.press('Escape');await page.getByRole('dialog').waitFor({state:'hidden'});
  return {status:'PASS',scope:'actual server process restart preserves employee status, case closure, four business receipts and three original links; keyboard Tab/Escape'};
}
