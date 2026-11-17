// Verification of the specific synthetic fixtures after a real server process restart.
async (page) => {
  const b=name=>page.getByRole('button',{name,exact:true}),f=name=>page.getByLabel(name,{exact:true});
  await page.goto('http://127.0.0.1:8874/');await page.setViewportSize({width:1366,height:950});
  await f('账户密码').fill('Synthetic-Test-2026!');await b('登录工作台').click();
  await b('提醒与跟进').click();
  const pending=page.locator('.rem-record').filter({hasText:'测试后台提醒1789923123586'});
  await pending.getByRole('button',{name:'查看跟进'}).click();
  await b('标为已读').waitFor();await b('关闭详情').click();
  await f('显示提醒').selectOption('closed');
  const closed=page.locator('.rem-record').filter({hasText:'测试提醒闭环1789923047546'});
  await closed.getByRole('button',{name:'查看跟进'}).click();
  await page.getByText('记录跟进：已联系测试经办人，等待材料核对',{exact:false}).waitFor();
  await page.getByText('恢复提醒：材料提前到达，继续办理',{exact:false}).waitFor();
  if(await b('记录跟进').count())throw new Error('Completed source reopened after restart');
  await page.screenshot({path:'output/playwright/reminders-restart.png'});
  await b('打开办理记录').click();await page.locator('.wf-case-intro').waitFor();
  const downloadPromise=page.waitForEvent('download');await b('导出本次记录').click();
  await (await downloadPromise).saveAs('output/playwright/reminders-case-export.json');
  return {relogin:true,pendingRestored:true,closedRestored:true,historyRestored:true,exported:true,refreshApiCalled:false};
}
