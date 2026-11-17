// CLI run-code. B-10 must already be enabled on a dedicated synthetic instance.
// All mutations use visible controls; the script never calls business APIs directly.
async (page) => {
  if(page.url()!=='http://127.0.0.1:8874/')throw new Error('Dedicated SOP test instance required');
  const passed=[],errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  const button=name=>page.getByRole('button',{name,exact:true});
  const field=name=>page.getByLabel(name,{exact:true});
  const dialog=page.getByRole('dialog');
  const title='测试浏览器采购闭环-'+Date.now();
  const confirm=async()=>field('我已核对以上内容，确认记录本次操作。').check();
  const success=async()=>page.locator('#dialog-body .wf-case-intro').waitFor();
  const fillAction=async(name)=>{
    await field('本次说明或原因').fill('测试人员已核对，保存本次办理依据');
    if(name==='记录本步完成')await field('办理结果依据（人工核对记录）').fill('测试凭据编号 DEMO-01，已线下核验。无真实交易。');
    await confirm();await dialog.getByRole('button',{name,exact:true}).click();
  };
  await page.reload();await button('流程办理 办').click();
  await button('新建办理').click();
  await page.locator('#wf-case-template').selectOption({label:'办公采购与验收入账资料 · 第 1 版'});
  await field('本次事项名称').fill(title);
  await field('采购申请编号（结案前必填）').fill('DEMO-PO-001');
  await field('需求明细与用途（结案前必填）').fill('测试办公电脑一台，用于隔离验证');
  await field('申请金额（结案前必填）').fill('243.00');
  // Supplier deliberately missing: collection first, no fake all-ready status.
  await field('我确认这里只填写测试资料，不含真实人员或合同信息。').check();
  await button('建立办理记录').click();await success();
  if(!(await dialog.innerText()).includes('请补充：供应商及报价依据'))throw new Error('Missing-input hint absent');
  passed.push('create with missing inputs and visible blocker');
  await button('检查并结案').click();await fillAction('检查并结案');
  await page.locator('#dialog-error').filter({hasText:'还有步骤未处理'}).waitFor();
  await button('返回办理记录').click();await success();
  await button('补充或修改材料').click();
  await field('供应商及报价依据（结案前必填）').fill('测试供应商；测试报价 DEMO-Q-01');
  await field('补充或修改原因').fill('补齐测试报价材料');await confirm();
  await button('保存材料并重新检查').click();await success();
  for(let i=0;i<3;i++){await button('记录本步完成').click();await fillAction('记录本步完成');await success();}
  await button('补充或修改材料').click();
  await field('申请金额（结案前必填）').fill('244.00');
  await field('补充或修改原因').fill('更正测试金额，需要重新确认');await confirm();
  await button('保存材料并重新检查').click();await success();
  if(await page.locator('.wf-handled').count()!==0)throw new Error('Changed amount kept prior approvals');
  passed.push('material correction invalidates prior approval and dependent work');
  await page.setViewportSize({width:1366,height:950});
  await page.screenshot({path:'output/playwright/sop-desktop.png'});
  await page.setViewportSize({width:390,height:844});
  const overflow=await page.evaluate(()=>({body:document.documentElement.scrollWidth>innerWidth,dialog:document.querySelector('dialog').scrollWidth>document.querySelector('dialog').clientWidth+1}));
  if(overflow.body||overflow.dialog)throw new Error('Mobile horizontal overflow: '+JSON.stringify(overflow));
  await page.screenshot({path:'output/playwright/sop-mobile.png'});
  await button('暂停办理').click();await fillAction('暂停办理');await success();
  await button('恢复办理').click();await fillAction('恢复办理');await success();
  passed.push('mobile no horizontal overflow and pause/resume');
  await page.setViewportSize({width:1366,height:950});
  for(let i=0;i<6;i++){await button('记录本步完成').click();await fillAction('记录本步完成');await success();}
  await button('检查并结案').click();await fillAction('检查并结案');await success();
  await dialog.getByText('已结案',{exact:true}).waitFor();
  const downloaded=page.waitForEvent('download');await button('导出本次记录').click();
  const download=await downloaded;
  if(!download.suggestedFilename().startsWith('办理记录-admin-'))throw new Error('Wrong domain export');
  await download.saveAs('output/playwright/sop-case-export.json');
  passed.push('six-step completion, close, real browser download');
  await button('重新打开办理').click();await fillAction('重新打开办理');await success();
  await button('退回重新办理').first().click();await fillAction('退回重新办理');await success();
  if(await page.locator('.wf-handled').count()!==0)throw new Error('Return did not invalidate descendants');
  await button('关闭详情').click();await dialog.waitFor({state:'hidden'});
  await page.reload();await button('流程办理 办').click();
  await page.locator('article.record').filter({hasText:title}).getByRole('button',{name:'查看办理',exact:true}).click();await success();
  if(!(await dialog.innerText()).includes('244.00'))throw new Error('Refresh lost corrected amount');
  await page.keyboard.press('Tab');
  if(!await page.evaluate(()=>document.querySelector('dialog').contains(document.activeElement)))throw new Error('Focus escaped modal');
  await page.keyboard.press('Escape');await dialog.waitFor({state:'hidden'});
  passed.push('reopen/return, reload persistence, keyboard modal focus/Escape');
  if(errors.length)throw new Error('Browser JS errors: '+errors.join('; '));
  return {status:'PASS',scope:'SOP manual records only; not actual purchasing execution',passed,errors};
}
