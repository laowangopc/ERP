// Visible query -> native catalog journey on the existing synthetic employee, no replayed mutations.
async (page) => {
  if(page.url()!=='http://127.0.0.1:18875/')throw new Error('Dedicated synthetic loopback fixture required');
  // Dedicated fixture identity verified against fixture.json before this run.
  const fixture={employee_id:'6c44adc7-3adc-46a8-b0f6-bb020980aa39'};
  const out='D:/CodexRuntime/function-agents-integration/employee-materials-browser-profile-20261007/output/playwright/';
  const errors=[],external=[],responses=[],b=name=>page.getByRole('button',{name,exact:true}),f=name=>page.getByLabel(name,{exact:true});
  page.on('pageerror',e=>errors.push(e.message));
  page.on('request',r=>{if(/^https?:/.test(r.url())&&!r.url().startsWith('http://127.0.0.1:18875/'))external.push(r.url());});
  await page.setViewportSize({width:1366,height:950});
  await page.reload();
  if(await b('登录工作台').isVisible()){
    await f('账户').fill('admin');await f('账户密码').fill('Synthetic-Test-2026!');await b('登录工作台').click();
  }
  await page.getByRole('button',{name:'智能体中心',exact:false}).waitFor();
  const beforeResponse=await page.request.get('http://127.0.0.1:18875/api/people/employment/'+fixture.employee_id);
  if(!beforeResponse.ok())throw new Error('Native employee read failed');
  const before=await beforeResponse.json();
  await page.getByRole('button',{name:'智能体中心',exact:false}).click();
  await page.getByRole('button',{name:'人力智能体 入离职与交接清单',exact:true}).click();
  await page.getByRole('combobox',{name:'当前助手',exact:true}).selectOption('people');
  await page.getByRole('textbox',{name:'你想了解什么？',exact:true}).fill('员工材料还缺哪些，需要补收什么？');
  await page.locator('#agent-form').getByRole('checkbox',{name:'我确认这里只填写测试资料，不含真实人员或合同信息。',exact:true}).check();
  const responsePromise=page.waitForResponse(r=>r.url().endsWith('/api/agents/people/ask')&&r.request().method()==='POST');
  await b('核对当前记录').click();
  const response=await responsePromise;responses.push(response.status());
  if(!response.ok())throw new Error('HR material query failed');
  const result=await response.json();
  if(result.mode!=='deterministic-local'||result.model!==null||result.mutated!==false||result.model_summary!==null)throw new Error('Query must remain deterministic and read-only');
  if(!result.answer.includes('核准的办公安排')||!result.answer.includes('虚构材料经办人')||!result.answer.includes('2026-10-07'))throw new Error('Missing material/owner/due in actual answer');
  if(!result.evidence.some(item=>item.id===fixture.employee_id&&item.kind==='review'&&item.source==='employee_materials'))throw new Error('Native source attribution missing');
  await page.locator('#agent-result').getByText(result.answer,{exact:true}).waitFor();
  await b('打开员工材料').waitFor();
  await page.locator('#agent-result').scrollIntoViewIfNeeded();
  await page.screenshot({path:out+'catalog-agent-answer-desktop.png'});
  await page.setViewportSize({width:390,height:844});
  await page.locator('#agent-result').scrollIntoViewIfNeeded();
  if(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth))throw new Error('Agent mobile overflow');
  await page.screenshot({path:out+'catalog-agent-answer-mobile.png'});
  await b('打开员工材料').click();
  await page.getByRole('heading',{name:'测试材料同事 · 员工材料与档案',exact:true}).waitFor();
  await page.getByText('补收负责人：虚构材料经办人',{exact:false}).waitFor();
  await page.getByText('待补交 · 必收材料',{exact:true}).waitFor();
  await page.getByText('补交与核对历史（4）',{exact:true}).click();
  if(await page.getByRole('link',{name:'下载此前核对原件',exact:true}).count()!==2)throw new Error('Prior material originals/history lost');
  if(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth||document.querySelector('dialog').scrollWidth>document.querySelector('dialog').clientWidth+1))throw new Error('Source mobile overflow');
  const copy=await page.locator('#dialog-body').innerText();
  if(/integrity_sha256|content_base64|material_catalog|facts_changed|版本号|幂等|undefined/.test(copy))throw new Error('Internal material copy leaked');
  await page.screenshot({path:out+'catalog-agent-return-mobile.png'});
  await page.setViewportSize({width:1366,height:950});
  await page.screenshot({path:out+'catalog-agent-return-desktop.png'});
  const afterResponse=await page.request.get('http://127.0.0.1:18875/api/people/employment/'+fixture.employee_id);
  if(!afterResponse.ok()||JSON.stringify(await afterResponse.json())!==JSON.stringify(before))throw new Error('Read-only query/navigation changed employee');
  if(errors.length||external.length)throw new Error(JSON.stringify({errors,external}));
  return {state:'PASS',employee_version:before.employee.version,page_errors:errors.length,external_requests:external.length,
    query_statuses:responses,mode:result.mode,checks:['native-missing-material-owner-due','deterministic-read-only-model-free',
      'answer-to-native-catalog','two-originals-four-history-items-retained','same-employee-before-after','desktop-mobile-no-overflow','ordinary-user-copy'],fixture_reused:true};
}
