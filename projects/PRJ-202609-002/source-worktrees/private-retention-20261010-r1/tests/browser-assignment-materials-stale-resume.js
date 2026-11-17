// Continue the existing second target after the verified late-save regression, without replaying preparation.
async (page) => {
  if(page.url()!=='http://127.0.0.1:18876/')throw new Error('Dedicated fictional fixture required');
  const employee='f88a510c-7435-47be-a8c9-163590cd950b';
  const out='D:/CodexRuntime/function-agents-integration/assignment-materials-browser-profile-20261007/output/playwright/';
  const errors=[],external=[],b=name=>page.getByRole('button',{name,exact:true}),f=name=>page.getByLabel(name,{exact:true});
  page.on('pageerror',e=>errors.push(e.message));page.on('request',r=>{if(!r.url().startsWith('http://127.0.0.1:18876/'))external.push(r.url());});
  const read=async()=>{const r=await page.request.get('http://127.0.0.1:18876/api/people/employment/'+employee);if(!r.ok())throw new Error('Read failed');return (await r.json()).employee;};
  const before=await read();if(before.version!==18||before.data.material_catalog.revision!==3)throw new Error('Unexpected prior fixture, no replay');
  const ctx=Object.values(before.data.assignment_material_contexts).find(c=>c.status==='prepared'&&c.after.department==='测试后续部门');
  const previous=Object.values(before.data.assignment_material_contexts).find(c=>c.status==='applied');
  if(!ctx||!previous)throw new Error('Prior target history missing');
  await b('提醒与跟进').click();await f('提醒所属职能').selectOption('people');await b('检查更新').click();await f('显示提醒').selectOption('all');
  let target=page.locator('.rem-record').filter({hasText:'补收目标岗位材料 · 后续新版本岗位安排'});
  await target.getByRole('button',{name:'查看跟进',exact:true}).click();await b('打开办理记录').click();
  if(await f('核对哪份材料').inputValue()!==ctx.id)throw new Error('Pending target source opened current material');
  await page.getByText('补收负责人：测试第二目标经办人 · 约定 2026-09-14 · 待跟进',{exact:true}).waitFor();
  await b('修订材料清单').click();await f('材料名称').fill('再次修订后的岗位材料');
  await f('清单批准依据').fill('测试再次核准 TARGET-THIRD');await f('本次清单说明').fill('变更后原目标材料核对失效，历史仍可查看');
  await f('我已核对以上内容，确认记录本次操作。').check();await b('确认保存材料清单').click();
  await page.getByText('清单或任职资料已变化，原核对仅可查看；请撤销旧核对后按最新资料重新准备目标材料。',{exact:true}).waitFor();
  await b('关闭详情').click();await b('提醒与跟进').click();await b('检查更新').click();
  target=page.locator('.rem-record').filter({hasText:'补收目标岗位材料 · 后续新版本岗位安排'});
  await target.getByRole('button',{name:'查看跟进',exact:true}).click();await b('打开办理记录').click();
  if(await f('核对哪份材料').inputValue()!==ctx.id)throw new Error('Stale target reminder redirected to current catalog');
  await page.getByText('原核对记录（仅查看，不作为本次办理依据） · 必收材料',{exact:true}).waitFor();
  const history=ctx.entries[ctx.requirements[0].key].history.length;
  await page.getByText('补交与核对历史（'+history+'）',{exact:true}).click();
  const article=page.locator('.wf-material').filter({has:page.getByRole('heading',{name:'后续新版本岗位安排',exact:true})});
  await page.setViewportSize({width:390,height:844});await article.scrollIntoViewIfNeeded();await page.screenshot({path:out+'target-stale-reminder-mobile.png'});
  if(await b('补交或更换后核对').isVisible()||await b('登记这次任职决定').count())throw new Error('Stale target writable');
  if(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth||document.querySelector('dialog').scrollWidth>document.querySelector('dialog').clientWidth+1))throw new Error('Mobile history overflow');
  await page.setViewportSize({width:1366,height:950});await article.scrollIntoViewIfNeeded();await page.screenshot({path:out+'target-stale-reminder-desktop.png'});
  await f('核对哪份材料').selectOption(previous.id);
  await page.getByText('这份目标核对仅供回溯，不作为新决定依据；原件和当时核对历史保留。',{exact:true}).waitFor();
  await page.getByText('补交与核对历史（2）',{exact:true}).click();
  const originalLink=page.getByRole('link',{name:'下载核对原件',exact:true});
  const original=await page.request.get('http://127.0.0.1:18876'+await originalLink.getAttribute('href'));
  if(!original.ok()||(await original.body()).toString()!=='Fictional approved new-job ordinary work arrangement')throw new Error('Old original unavailable');
  await originalLink.scrollIntoViewIfNeeded();await page.screenshot({path:out+'target-old-original-history-desktop.png'});
  await page.setViewportSize({width:390,height:844});await originalLink.scrollIntoViewIfNeeded();await page.screenshot({path:out+'target-old-original-history-mobile.png'});
  const after=await read();if(after.version!==19||after.data.role!=='测试新岗位'||errors.length||external.length)throw new Error('Unexpected mutation or browser requests/errors');
  return {state:'PASS',employee_id:employee,context_id:ctx.id,final_version:19,page_errors:0,external_requests:0,
    checks:['pending-target-source','stale-target-source-keeps-context','stale-target-read-only-history','old-applied-original-download','desktop-mobile-history-no-overflow']};
}
