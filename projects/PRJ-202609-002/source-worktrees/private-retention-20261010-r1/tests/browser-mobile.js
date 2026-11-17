// Continuation on completed records; real mobile viewport, still headless.
async (page) => {
  await page.setViewportSize({width:390,height:844});
  await page.getByRole('button',{name:'行政事务',exact:true}).click();
  if(await page.evaluate(()=>document.documentElement.scrollWidth > innerWidth)) throw new Error('Mobile overflow');
  await page.getByRole('button',{name:'查看办理',exact:true}).click();
  const dialog=page.getByRole('dialog');
  await dialog.getByText('可领用',{exact:true}).waitFor();
  if(await dialog.evaluate(e=>e.getBoundingClientRect().width > innerWidth)) throw new Error('Dialog overflow');
  await page.screenshot({path:'D:/CodexRuntime/function-agents-integration/output/playwright/browser-01/mobile-asset.png',fullPage:true});
  await page.getByRole('button',{name:'关闭详情',exact:true}).click();
  await page.setViewportSize({width:1440,height:960});
  await page.getByRole('button',{name:'合同法务 合',exact:true}).click();
  await page.locator('.record').getByText('已归档',{exact:true}).waitFor();
  await page.getByRole('button',{name:'人力事项 人',exact:true}).click();
  await page.locator('.record').getByText('已离职',{exact:true}).waitFor();
  await page.getByRole('button',{name:'财务票据 票',exact:true}).click();
  await page.getByText('票据工作台尚未启动，请使用联合启动脚本。',{exact:true}).waitFor();
  if(await page.getByRole('link',{name:'打开票据工作台 ↗'}).count()) throw new Error('False finance readiness');
  return {status:'PASS',checks:['archived contract','departed employee','asset returned','390px mobile without overflow','unavailable finance not falsely linked']};
}
