// Add a second fictional target through visible forms; persist its reminder before revising the catalog.
async (page) => {
  if(page.url()!=='http://127.0.0.1:18876/')throw new Error('Dedicated fictional fixture required');
  const employee='f88a510c-7435-47be-a8c9-163590cd950b';
  const out='D:/CodexRuntime/function-agents-integration/assignment-materials-browser-profile-20261007/output/playwright/';
  const errors=[],b=name=>page.getByRole('button',{name,exact:true}),f=name=>page.getByLabel(name,{exact:true});
  page.on('pageerror',e=>errors.push(e.message));
  const read=async()=>{const r=await page.request.get('http://127.0.0.1:18876/api/people/employment/'+employee);if(!r.ok())throw new Error('Read failed');return (await r.json()).employee;};
  const initial=await read();if(initial.version!==14||Object.keys(initial.data.assignment_material_contexts).length!==1)throw new Error('Unexpected prior fixture, no replay');
  await page.getByRole('button',{name:'人力事项',exact:false}).first().click();await b('查看办理').click();await b('员工材料与档案').click();
  await b('准备目标岗位材料').click();await f('目标岗位').fill('测试新岗位');await f('目标部门').fill('测试后续部门');
  await f('目标工作地点').fill('测试办公室');await f('核准的目标生效日期').fill('2026-09-14');
  await f('目标任职批准依据').fill('测试后续部门核准 TARGET-SECOND');await f('目标核对说明').fill('准备后续部门资料，先创建补收提醒再修订清单');
  await page.getByRole('checkbox',{name:'测试目标批准依据.txt',exact:true}).check();await f('我已核对以上内容，确认记录本次操作。').check();
  await b('保存并核对目标材料').click();await page.getByText('待补交 · 必收材料',{exact:true}).waitFor();
  let row=await read();const ctx=Object.values(row.data.assignment_material_contexts).find(c=>!initial.data.assignment_material_contexts[c.id]);
  await b('安排补收').click();await f('补收负责人').fill('测试第二目标经办人');await f('约定补收日期').fill('2026-09-14');
  await f('办理说明或原因').fill('补收测试后续部门普通材料');await f('我已核对以上内容，确认记录本次操作。').check();await b('核对并保存材料记录').click();
  await b('关闭详情').click();await b('提醒与跟进').click();await f('提醒所属职能').selectOption('people');await b('检查更新').click();await f('显示提醒').selectOption('all');
  let target=page.locator('.rem-record').filter({hasText:'补收目标岗位材料 · 后续新版本岗位安排'});
  await target.getByRole('button',{name:'查看跟进',exact:true}).click();await b('打开办理记录').click();
  if(await f('核对哪份材料').inputValue()!==ctx.id)throw new Error('Pending target reminder opened current material');
  await b('修订材料清单').click();await f('材料名称').fill('再次修订后的岗位材料');
  await f('清单批准依据').fill('测试再次核准 TARGET-THIRD');await f('本次清单说明').fill('变更后原目标材料核对失效，历史仍可查看');
  await f('我已核对以上内容，确认记录本次操作。').check();await b('确认保存材料清单').click();
  await b('关闭详情').click();await b('提醒与跟进').click();await b('检查更新').click();
  target=page.locator('.rem-record').filter({hasText:'补收目标岗位材料 · 后续新版本岗位安排'});
  await target.getByRole('button',{name:'查看跟进',exact:true}).click();await b('打开办理记录').click();
  if(await f('核对哪份材料').inputValue()!==ctx.id)throw new Error('Stale target reminder redirected to current catalog');
  await page.getByText('原核对记录（仅查看，不作为本次办理依据） · 必收材料',{exact:true}).waitFor();
  await page.getByText('补交与核对历史（1）',{exact:true}).click();
  const article=page.locator('.wf-material').filter({has:page.getByRole('heading',{name:'后续新版本岗位安排',exact:true})});
  await article.scrollIntoViewIfNeeded();await page.screenshot({path:out+'target-stale-reminder-mobile.png'});
  if(await b('补交或更换后核对').isVisible()||await b('登记这次任职决定').count())throw new Error('Stale target writable');
  if(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth||document.querySelector('dialog').scrollWidth>document.querySelector('dialog').clientWidth+1))throw new Error('Mobile history overflow');
  await page.setViewportSize({width:1366,height:950});await article.scrollIntoViewIfNeeded();await page.screenshot({path:out+'target-stale-reminder-desktop.png'});
  await f('核对哪份材料').selectOption(Object.keys(initial.data.assignment_material_contexts)[0]);
  await page.getByText('这份目标核对仅供回溯，不作为新决定依据；原件和当时核对历史保留。',{exact:true}).waitFor();
  await page.getByText('补交与核对历史（2）',{exact:true}).click();
  const originalLink=page.getByRole('link',{name:'下载核对原件',exact:true});
  const original=await page.request.get('http://127.0.0.1:18876'+await originalLink.getAttribute('href'));
  if(!original.ok()||(await original.body()).toString()!=='Fictional approved new-job ordinary work arrangement')throw new Error('Old applied target original unavailable');
  await originalLink.scrollIntoViewIfNeeded();await page.screenshot({path:out+'target-old-original-history-desktop.png'});
  await page.setViewportSize({width:390,height:844});await originalLink.scrollIntoViewIfNeeded();await page.screenshot({path:out+'target-old-original-history-mobile.png'});
  row=await read();if(row.version!==17||row.data.role!=='测试新岗位'||errors.length)throw new Error('Unexpected mutation or page errors');
  return {state:'PASS',employee_id:employee,context_id:ctx.id,final_version:17,page_errors:0,
    checks:['visible-second-target-followup','pending-reminder-correct-target','catalog-change-stale-reminder-correct-target',
      'stale-target-read-only','prior-applied-context-original-download-and-two-history-items','latest-copy-only-historical-authority','desktop-mobile-no-overflow']};
}
