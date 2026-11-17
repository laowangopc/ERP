// Real browser regression on the existing fictional target fixture; never reset or replay prior commands.
async (page) => {
  if(page.url()!=='http://127.0.0.1:18876/')throw new Error('Dedicated fictional fixture required');
  const employee='f88a510c-7435-47be-a8c9-163590cd950b';
  const out='D:/CodexRuntime/function-agents-integration/assignment-materials-browser-profile-20261007/output/playwright/';
  const b=name=>page.getByRole('button',{name,exact:true}),f=name=>page.getByLabel(name,{exact:true});
  const read=async()=>{const response=await page.request.get('http://127.0.0.1:18876/api/people/employment/'+employee);if(!response.ok())throw new Error('Fixture read failed');return (await response.json()).employee;};
  const before=await read();if(!before.data.code.startsWith('TEST-')||before.version<16)throw new Error('Unexpected fictional fixture');
  const context=Object.values(before.data.assignment_material_contexts).find(c=>c.status==='prepared'&&c.after.department==='测试后续部门');
  if(!context)throw new Error('Existing unfinished target required');
  const requirement=context.requirements[0];
  await page.reload();await page.getByRole('button',{name:'人力事项',exact:false}).first().click();
  await b('查看办理').click();await b('员工材料与档案').click();
  await f('核对哪份材料').selectOption(context.id);await page.getByText('批准依据：'+context.approval_reference+' · 待登记决定',{exact:true}).waitFor();
  await b('安排补收').click();await f('补收负责人').fill('测试第二目标经办人');
  await f('约定补收日期').fill('2026-09-14');await f('办理说明或原因').fill('虚构资料：验证关闭页面后迟到保存不抢回弹窗');
  await f('我已核对以上内容，确认记录本次操作。').check();
  let release,received,responseStatus;
  const held=new Promise(resolve=>release=resolve),captured=new Promise(resolve=>received=resolve);
  const routePattern='**/api/people/employment/'+employee+'/materials/'+requirement.key;
  await page.route(routePattern,async route=>{
    if(route.request().method()!=='POST'){await route.continue();return;}
    const response=await route.fetch();responseStatus=response.status();received();await held;await route.fulfill({response});
  });
  try{
    await b('核对并保存材料记录').click();
    await Promise.race([captured,new Promise((_,reject)=>setTimeout(()=>reject(new Error('Save capture timed out')),20000))]);
    if(responseStatus!==200)throw new Error('Actual save did not complete: '+responseStatus);
    await b('关闭详情').click();await b('提醒与跟进').click();
    if(await page.locator('#detail').evaluate(d=>d.open))throw new Error('Dialog already open before response release');
    release();await page.getByRole('status').filter({hasText:'员工材料记录已保存。'}).waitFor();
    const after=await read(),reopened=await page.locator('#detail').evaluate(d=>d.open);
    const scenario=reopened?'red':'green';await page.screenshot({path:out+'material-late-save-'+scenario+'.png'});
    if(after.version!==before.version+1)throw new Error('Save missing or duplicated');
    if(reopened)throw new Error('MATERIAL_DIALOG_RACE: successful delayed save reopened a closed dialog on Reminders; employee_version='+after.version);
    await b('检查更新').click();
    return {state:'PASS',scenario:'delayed-real-save-close-and-navigate',version_before:before.version,version_after:after.version,
      context_id:context.id,save_completed_once:true,closed_dialog_stayed_closed:true,reminder_controls_usable:true};
  }finally{release();await page.unroute(routePattern);}
}
