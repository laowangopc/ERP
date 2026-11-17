// Continue the existing fictional target after the query locator failure; no mutation replay.
async (page) => {
  if(page.url()!=='http://127.0.0.1:18876/')throw new Error('Dedicated fictional fixture required');
  const employee='f88a510c-7435-47be-a8c9-163590cd950b';
  const out='D:/CodexRuntime/function-agents-integration/assignment-materials-browser-profile-20261007/output/playwright/';
  const errors=[],external=[],b=name=>page.getByRole('button',{name,exact:true}),f=name=>page.getByLabel(name,{exact:true});
  page.on('pageerror',e=>errors.push(e.message));page.on('request',r=>{if(/^https?:/.test(r.url())&&!r.url().startsWith('http://127.0.0.1:18876/'))external.push(r.url());});
  const read=async()=>{const r=await page.request.get('http://127.0.0.1:18876/api/people/employment/'+employee);if(!r.ok())throw new Error('Employee read failed');return (await r.json()).employee;};
  const before=await read(),contexts=Object.values(before.data.assignment_material_contexts||{});
  if(contexts.length!==1||contexts[0].status!=='prepared'||contexts[0].entries[contexts[0].requirements[0].key].decision!=='pending')throw new Error('Unexpected existing fixture, no replay');
  const ctx=contexts[0];
  await page.getByRole('combobox',{name:'当前助手',exact:true}).selectOption('people');
  await page.getByRole('textbox',{name:'你想了解什么？',exact:true}).fill('员工材料还缺哪些？');
  await page.locator('#agent-form').getByRole('checkbox',{name:'我确认这里只填写测试资料，不含真实人员或合同信息。',exact:true}).check();
  const responsePromise=page.waitForResponse(r=>r.url().endsWith('/api/agents/people/ask')&&r.request().method()==='POST');
  await b('核对当前记录').click();const response=await responsePromise;if(!response.ok())throw new Error('Target material query failed');
  const answer=await response.json();
  if(answer.model!==null||answer.mutated!==false||!answer.answer.includes('测试目标经办人')||!answer.evidence.some(e=>e.context_id===ctx.id))throw new Error('Target query lost independent guidance');
  await b('打开目标岗位材料').click();await page.getByText('补收负责人：测试目标经办人',{exact:false}).waitFor();
  if(await f('核对哪份材料').inputValue()!==ctx.id||JSON.stringify(await read())!==JSON.stringify(before))throw new Error('Query/source not read-only or wrong target');
  await page.screenshot({path:out+'target-agent-source-mobile.png'});
  await page.setViewportSize({width:1366,height:950});await page.screenshot({path:out+'target-agent-source-desktop.png'});
  await b('上传材料原件').click();
  await f('选择材料原件').setInputFiles({name:'测试新岗位普通材料.txt',mimeType:'text/plain',buffer:Buffer.from('Fictional approved new-job ordinary work arrangement')});
  await f('上传说明').fill('补交已核准普通新岗位安排');await b('保存材料原件').click();
  await b('补交或更换后核对').click();await f('本次核对原件').selectOption({label:'测试新岗位普通材料.txt'});
  await f('办理说明或原因').fill('对照核准目标岗位核对普通材料，不替代人事决定');
  await f('我已核对以上内容，确认记录本次操作。').check();await b('核对并保存材料记录').click();
  await b('登记这次任职决定').click();
  if(await f('新岗位').inputValue()!=='测试新岗位'||await f('使用哪份目标材料核对').inputValue()!==ctx.id||await f('我已核对以上内容，确认记录本次操作。').isChecked())throw new Error('Decision target not prefilled or human confirmation bypassed');
  await page.screenshot({path:out+'target-decision-desktop.png'});
  await f('我已核对以上内容，确认记录本次操作。').check();await b('核对并保存决定').click();
  await page.getByRole('heading',{name:'测试新岗位',exact:true}).waitFor();
  const applied=await read(),stored=applied.data.assignment_material_contexts[ctx.id];
  if(applied.data.role!=='测试新岗位'||stored.status!=='applied'||applied.data.employment_history[0].material_context_id!==ctx.id)throw new Error('Visible decision not applied');
  const entry=applied.data.material_catalog.entries[ctx.requirements[0].key];
  if(entry.decision!=='accepted'||entry.history.at(-1).action!=='assignment_adopt'||applied.data.originals.length!==2||stored.entries[ctx.requirements[0].key].history.length!==2)throw new Error('Current adoption or original/target history lost');
  await b('关闭详情').click();await page.getByRole('button',{name:'人力事项',exact:false}).first().click();await b('查看办理').click();await b('员工材料与档案').click();
  await page.getByText('原件已核对 · 必收材料',{exact:true}).waitFor();
  await b('修订材料清单').click();await f('材料名称').fill('后续新版本岗位安排');
  await f('清单批准依据').fill('测试后续清单核准 TARGET-NEXT');await f('本次清单说明').fill('修订后仍保留旧目标核对原件与历史');
  await f('我已核对以上内容，确认记录本次操作。').check();await b('确认保存材料清单').click();
  await f('核对哪份材料').selectOption(ctx.id);
  await page.getByText('原核对记录（仅查看，不作为本次办理依据） · 必收材料',{exact:true}).waitFor();
  await page.getByText('补交与核对历史（2）',{exact:true}).click();
  if(await b('补交或更换后核对').isVisible()||await b('登记这次任职决定').count()||!await page.getByRole('link',{name:'下载核对原件',exact:true}).isVisible())throw new Error('Old target history hidden or mutable');
  const copy=await page.locator('#dialog-body').innerText();if(/undefined|integrity_sha256|assignment_material_contexts|context_stale|幂等/.test(copy))throw new Error('Internal UI copy leaked');
  await page.screenshot({path:out+'target-archived-desktop.png'});await page.setViewportSize({width:390,height:844});
  if(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth||document.querySelector('dialog').scrollWidth>document.querySelector('dialog').clientWidth+1))throw new Error('Archived mobile overflow');
  await page.screenshot({path:out+'target-archived-mobile.png'});
  if(errors.length||external.length)throw new Error(JSON.stringify({errors,external}));
  return {state:'PASS',employee_id:employee,context_id:ctx.id,final_version:(await read()).version,
    checks:['query-target-owner-due','source-read-only-correct-context','target-upload-accept',
      'prefilled-decision-human-confirmation-required','current-adoption-retains-target-originals-and-history',
      'catalog-change-archived-target-view-read-only','desktop-mobile-no-overflow','ordinary-user-copy'],page_errors:0,external_requests:0};
}
