// Actual visible target-material forms; read-only requests only for assertions.
async (page) => {
  if(page.url()!=='http://127.0.0.1:18876/')throw new Error('Dedicated fictional fixture required');
  const employee='f88a510c-7435-47be-a8c9-163590cd950b';
  const out='D:/CodexRuntime/function-agents-integration/assignment-materials-browser-profile-20261007/output/playwright/';
  const errors=[],external=[],b=name=>page.getByRole('button',{name,exact:true}),f=name=>page.getByLabel(name,{exact:true});
  page.on('pageerror',e=>errors.push(e.message));
  page.on('request',r=>{if(/^https?:/.test(r.url())&&!r.url().startsWith('http://127.0.0.1:18876/'))external.push(r.url());});
  const read=async()=>{const response=await page.request.get('http://127.0.0.1:18876/api/people/employment/'+employee);if(!response.ok())throw new Error('Read employee failed');return response.json();};
  await page.setViewportSize({width:1366,height:950});
  if(await b('员工材料与档案').count())await b('员工材料与档案').click();
  const existing=(await read()).employee;
  if(Object.keys(existing.data.assignment_material_contexts||{}).length)throw new Error('Prior target preparation retained; do not replay it');
  if(!existing.data.material_catalog.requirements.length){
  await b('修订材料清单').click();await b('增加材料条目').click();
  await f('材料名称').fill('新岗位核准安排');await f('适用岗位（可空）').fill('测试新岗位');
  await page.getByRole('checkbox',{name:'任职变更',exact:true}).check();
  await f('清单批准依据').fill('测试材料清单核准 TARGET-CATALOG');
  await f('本次清单说明').fill('只有测试新岗位需核对这份普通工作安排');
  await f('我已核对以上内容，确认记录本次操作。').check();await b('确认保存材料清单').click();
  }else if(existing.data.material_catalog.requirements.length!==1||existing.data.material_catalog.requirements[0].label!=='新岗位核准安排'||existing.data.material_catalog.requirements[0].when.role!=='测试新岗位')throw new Error('Unexpected prior fixture catalog');
  await page.getByText('本阶段不适用 · 必收材料',{exact:true}).waitFor();
  const current=(await read()).employee;
  await b('准备目标岗位材料').click();await f('目标岗位').fill('测试新岗位');
  await f('目标部门').fill('测试研发部');await f('目标工作地点').fill('测试办公室');
  await f('核准的目标生效日期').fill('2026-09-14');
  await f('目标任职批准依据').fill('测试调岗核准 TARGET-APPROVAL');
  await f('目标核对说明').fill('准备普通新岗位安排，不覆盖现有档案');
  await page.getByRole('checkbox',{name:'测试目标批准依据.txt',exact:true}).check();
  await f('我已核对以上内容，确认记录本次操作。').check();await b('保存并核对目标材料').click();
  await page.getByText('待补交 · 必收材料',{exact:true}).waitFor();
  const prepared=(await read()).employee,ctx=Object.values(prepared.data.assignment_material_contexts)[0];
  if(prepared.data.role!==current.data.role||JSON.stringify(prepared.data.material_catalog)!==JSON.stringify(current.data.material_catalog))throw new Error('Target preparation overwrote current facts/catalog');
  if(await b('登记这次任职决定').count())throw new Error('Incomplete target materials enabled commit');
  await b('安排补收').click();await f('补收负责人').fill('测试目标经办人');await f('约定补收日期').fill('2026-09-14');
  await f('办理说明或原因').fill('今天补交核准的新岗位普通工作安排');
  await f('我已核对以上内容，确认记录本次操作。').check();await b('核对并保存材料记录').click();
  await page.getByText('补收负责人：测试目标经办人',{exact:false}).waitFor();
  await page.screenshot({path:out+'target-pending-desktop.png'});
  await page.setViewportSize({width:390,height:844});
  if(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth||document.querySelector('dialog').scrollWidth>document.querySelector('dialog').clientWidth+1))throw new Error('Mobile target overflow');
  await page.screenshot({path:out+'target-pending-mobile.png'});
  await f('核对哪份材料').selectOption('');await page.getByText('本阶段不适用 · 必收材料',{exact:true}).waitFor();
  await f('核对哪份材料').selectOption(ctx.id);await page.getByText('待补交 · 必收材料',{exact:true}).waitFor();
  await b('关闭详情').click();await page.getByRole('button',{name:'智能体中心',exact:false}).click();
  await page.getByRole('button',{name:'人力智能体 入离职与交接清单',exact:true}).click();
  await page.getByRole('combobox',{name:'当前助手',exact:true}).selectOption('people');await page.getByRole('textbox',{name:'你想了解什么？',exact:true}).fill('员工材料还缺哪些？');
  await page.locator('#agent-form').getByRole('checkbox',{name:'我确认这里只填写测试资料，不含真实人员或合同信息。',exact:true}).check();
  const before=(await read()).employee;
  const responsePromise=page.waitForResponse(r=>r.url().endsWith('/api/agents/people/ask')&&r.request().method()==='POST');
  await b('核对当前记录').click();const response=await responsePromise;if(!response.ok())throw new Error('Target material query failed');
  const answer=await response.json();
  if(answer.model!==null||answer.mutated!==false||!answer.answer.includes('测试目标经办人')||!answer.evidence.some(e=>e.context_id===ctx.id))throw new Error('Target query lost independent guidance');
  await b('打开目标岗位材料').click();await page.getByText('补收负责人：测试目标经办人',{exact:false}).waitFor();
  if(await f('核对哪份材料').inputValue()!==ctx.id)throw new Error('Agent opened current materials instead of target');
  if(JSON.stringify((await read()).employee)!==JSON.stringify(before))throw new Error('Query/source navigation mutated employee');
  await page.screenshot({path:out+'target-agent-source-mobile.png'});
  await page.setViewportSize({width:1366,height:950});await page.screenshot({path:out+'target-agent-source-desktop.png'});
  if(errors.length||external.length)throw new Error(JSON.stringify({errors,external}));
  return {state:'PASS',employee_id:employee,context_id:ctx.id,employee_version:before.version,
    checks:['visible-catalog-and-target-preparation','missing-target-blocks-commit-entry','current-target-independent',
      'followup-owner-due','agent-read-only-local-target-attribution','agent-opens-correct-target','desktop-mobile-no-overflow'],page_errors:0,external_requests:0};
}
