// Resume the existing, still-live synthetic fixture; do not restart or replay mutations.
async (page) => {
  if(page.url()!=='http://127.0.0.1:18875/')throw new Error('Dedicated synthetic fixture required');
  const errors=[],b=name=>page.getByRole('button',{name,exact:true}),f=name=>page.getByLabel(name,{exact:true});
  const out='D:/CodexRuntime/function-agents-integration/employee-materials-browser-profile-20261007/output/playwright/';
  page.on('pageerror',e=>errors.push(e.message));
  await page.setViewportSize({width:1366,height:950});
  if(await page.getByRole('button',{name:'关闭详情',exact:true}).isVisible())await page.getByRole('button',{name:'关闭详情',exact:true}).click();
  await b('提醒与跟进').click();await f('提醒所属职能').selectOption('people');await b('检查更新').click();
  await page.getByText('补收员工材料 · 核准的办公安排',{exact:false}).waitFor();
  await page.screenshot({path:out+'catalog-reminder-desktop.png'});
  await b('查看跟进').click();await b('打开办理记录').click();
  await page.getByRole('heading',{name:'测试材料同事 · 员工材料与档案',exact:true}).waitFor();
  await page.getByText('待补交 · 必收材料',{exact:true}).waitFor();
  await page.getByText('补收负责人：虚构材料经办人',{exact:false}).waitFor();
  await page.getByText('补交与核对历史（4）',{exact:true}).click();
  if(await page.getByRole('link',{name:'下载此前核对原件',exact:true}).count()!==2)throw new Error('Prior original references lost after reopen');
  const text=await page.locator('#dialog-body').innerText();
  if(/integrity_sha256|content_base64|material_catalog|facts_changed|版本号|幂等|undefined/.test(text))throw new Error('Internal terms leaked');
  await page.screenshot({path:out+'catalog-reminder-return-desktop.png'});
  await page.setViewportSize({width:390,height:844});
  if(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth||document.querySelector('dialog').scrollWidth>document.querySelector('dialog').clientWidth+1))throw new Error('Narrow reminder return overflow');
  await page.locator('#dialog-body').evaluate(el=>el.scrollTop=0);
  await page.screenshot({path:out+'catalog-reminder-return-mobile.png'});
  if(errors.length)throw new Error(JSON.stringify(errors));
  return {state:'PASS',page_errors:errors.length,checks:['existing-followup-reminder','reminder-returns-to-materials-not-assignment','reopen-retains-history-and-originals','desktop-mobile-return-no-overflow','no-internal-copy'],fixture_not_restarted:true};
}
