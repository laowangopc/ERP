// Latest assets: closed target reminder must open old target, not current material catalog.
async (page) => {
  if(page.url()!=='http://127.0.0.1:18876/')throw new Error('Dedicated fictional fixture required');
  const employee='f88a510c-7435-47be-a8c9-163590cd950b',ctx='1077172b-dbf2-4beb-916f-37f7dd49c5e7';
  const out='D:/CodexRuntime/function-agents-integration/assignment-materials-browser-profile-20261007/output/playwright/';
  const errors=[],b=name=>page.getByRole('button',{name,exact:true}),f=name=>page.getByLabel(name,{exact:true});
  page.on('pageerror',e=>errors.push(e.message));
  const read=async()=>{const r=await page.request.get('http://127.0.0.1:18876/api/people/employment/'+employee);if(!r.ok())throw new Error('Read failed');return (await r.json()).employee;};
  const before=await read();if(before.version!==14||before.data.assignment_material_contexts[ctx].status!=='applied')throw new Error('Unexpected prior fixture');
  await page.reload();await b('提醒与跟进').click();await f('提醒所属职能').selectOption('people');
  await b('检查更新').click();await f('显示提醒').selectOption('all');
  const target=page.locator('.rem-record').filter({hasText:'补收目标岗位材料 · 新岗位核准安排'});
  await target.getByRole('button',{name:'查看跟进',exact:true}).click();await b('打开办理记录').click();
  if(await f('核对哪份材料').inputValue()!==ctx)throw new Error('Old target reminder redirected to current material catalog');
  await page.getByText('这份目标核对仅供回溯，不作为新决定依据；原件和当时核对历史保留。',{exact:true}).waitFor();
  await page.getByText('原核对记录（仅查看，不作为本次办理依据） · 必收材料',{exact:true}).waitFor();
  await page.getByText('补交与核对历史（2）',{exact:true}).click();
  const article=page.locator('.wf-material').filter({has:page.getByRole('heading',{name:'新岗位核准安排',exact:true})});
  await article.scrollIntoViewIfNeeded();await page.screenshot({path:out+'target-reminder-history-mobile.png'});
  const link=article.getByRole('link',{name:'下载核对原件',exact:true});
  const original=await page.request.get(await link.getAttribute('href').then(path=>'http://127.0.0.1:18876'+path));
  if(!original.ok()||(await original.body()).toString()!=='Fictional approved new-job ordinary work arrangement')throw new Error('Historical target original unavailable');
  if(await b('补交或更换后核对').isVisible()||await b('登记这次任职决定').count())throw new Error('Archived target writable');
  if(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth||document.querySelector('dialog').scrollWidth>document.querySelector('dialog').clientWidth+1))throw new Error('Mobile history overflow');
  await page.setViewportSize({width:1366,height:950});await article.scrollIntoViewIfNeeded();await page.screenshot({path:out+'target-reminder-history-desktop.png'});
  if(JSON.stringify(await read())!==JSON.stringify(before)||errors.length)throw new Error('Historical view mutated employee or page error');
  return {state:'PASS',employee_id:employee,context_id:ctx,employee_version:14,page_errors:0,
    checks:['latest-assets-reloaded','closed-stale-target-reminder-stays-in-target','old-receipt-and-original-download',
      'old-context-not-current-authority','historical-context-read-only','same-employee-before-after','desktop-mobile-no-overflow']};
}
