// Dedicated synthetic browser journey; business writes only through visible forms.
async(page)=>{
  if(page.url()!=='http://127.0.0.1:8874/')throw new Error('Dedicated instance required');
  const errors=[],b=n=>page.getByRole('button',{name:n,exact:true}),f=n=>page.getByLabel(n,{exact:true});
  page.on('pageerror',e=>errors.push(e.message));await page.setViewportSize({width:1366,height:950});await page.reload();
  const stamp=String(Date.now()),assetName='测试生命周期电脑'+stamp,code='TEST-ASSET-'+stamp;
  const today=new Date().toLocaleDateString('sv-SE',{timeZone:'Asia/Shanghai'});
  const confirm=()=>f('我已核对以上内容，确认记录本次操作。').check();
  const staff=[];
  for(const suffix of ['甲','乙']){
    const name='测试资产同事'+suffix+stamp;staff.push(name);
    await b('人力事项 人').click();await b('新增员工').click();await f('姓名').fill(name);
    await f('员工编号').fill('TEST-ASSET-'+suffix.charCodeAt(0)+'-'+stamp);await f('岗位').fill('测试运营');
    await f('入职日期').fill(today);await f('试用期结束').fill(today);
    await f('我确认这里只填写测试资料，不含真实人员或合同信息。').check();await b('建立入职清单').click();
    await page.locator('.record').filter({hasText:name}).getByRole('button',{name:'查看办理'}).click();
    for(let i=0;i<3;i++){await b('确认已办').first().click();await page.locator('.task-done').nth(i).waitFor();}
    await b('确认入职完成').click();await f('办理说明 / 结果依据').fill('虚构入职事项均已人工核对');await confirm();
    await page.locator('#action-form').getByRole('button',{name:'确认入职完成',exact:true}).click();await page.getByRole('dialog').waitFor({state:'hidden'});
  }
  await b('行政事务 行').click();await b('新增行政申请').click();await f('事项类型').selectOption('asset');
  await f('事项编号').fill(code);await f('事项名称').fill(assetName);await f('跟进日期').fill(today);await f('申请金额（元，无金额填 0）').fill('3000');
  await f('申请说明').fill('虚构资产生命周期验收');await f('我确认这里只填写测试资料，不含真实人员或合同信息。').check();await b('保存申请').click();
  const row=page.locator('.record').filter({hasText:assetName});
  const detail=async()=>{await row.getByRole('button',{name:'查看办理'}).click();};
  const legacy=async(label)=>{await b(label).click();await f('办理说明 / 结果依据').fill('虚构线下结果已核对');await confirm();await page.locator('#action-form button.primary').click();await page.getByRole('dialog').waitFor({state:'hidden'});};
  await detail();await legacy('确认批准');await detail();await legacy('登记验收入库');
  await detail();await b('资产办理与历史').click();await b('上传资产依据').click();
  await f('选择资产原件').setInputFiles('D:/CodexRuntime/function-agents-integration/output/playwright/asset-evidence.txt');
  await f('上传说明').fill('虚构盘点交接与批准依据');await b('保存资产原件').click();await b('登记保管位置').waitFor();
  const save=async()=>{await f('实际办理日期').fill(today);await f('办理说明').fill('虚构事实已经人工核对，本次操作保留依据');await f('asset-evidence.txt').check();await confirm();await b('核对并保存资产办理').click();await page.locator('.wf-case-intro').waitFor();};
  await b('登记保管位置').click();await f('核准保管位置').fill('测试仓库 A');await save();
  await b('关闭详情').click();await detail();await b('登记领用').click();
  await f('领用人').selectOption({label:staff[0]+' · TEST-ASSET-'+ '甲'.charCodeAt(0)+'-'+stamp});await confirm();await page.locator('#action-form button.primary').click();await page.getByRole('dialog').waitFor({state:'hidden'});
  await detail();await b('资产办理与历史').click();await b('登记保管人交接').click();
  await f('核准保管人').selectOption({label:staff[1]+' · TEST-ASSET-'+ '乙'.charCodeAt(0)+'-'+stamp});await f('核准保管位置').fill('测试办公室 B');await save();
  await b('登记送修').click();await f('维修服务方').fill('测试维修商');await f('预计完成日期').fill(today);await f('批准依据或记录编号').fill('REPAIR-APPROVAL-01');await save();
  await b('关闭详情').click();await b('提醒与跟进').click();await f('提醒所属职能').selectOption('admin');await b('检查更新').click();
  await page.locator('.rem-record').filter({hasText:assetName}).filter({hasText:'核对维修结果'}).getByRole('button',{name:'查看跟进'}).click();
  await b('记录跟进').click();await f('跟进说明').fill('虚构维修结果已收到，等待登记验收');await page.locator('#rem-action button.primary').click();await b('打开办理记录').click();
  await b('登记维修结果').click();await f('核准处理结果').selectOption('working');await f('已核对维修金额（元）').fill('25.50');await save();
  await b('关闭详情').click();await detail();await legacy('登记归还');
  await b('资产盘点').click();await b('新建盘点').click();await f('盘点名称').fill('测试资产盘点'+stamp);await f('盘点完成期限').fill(today);await f(code+' · '+assetName).check();await confirm();await b('建立盘点批次').click();
  await b('登记实物盘点').click();await f('实物状况').selectOption('working');await f('实际保管位置').fill('测试实际仓库 C');await f('实际盘点日期').fill(today);await f('盘点说明').fill('实物已找到，位置与台账不一致');await f('asset-evidence.txt').check();await confirm();await b('保存实物盘点').click();
  await page.getByText('发现差异，待处理',{exact:true}).waitFor();await page.screenshot({path:'output/playwright/assets-inventory-difference.png'});
  await b('核对并结束盘点').click();await f('结束说明').fill('测试不得在差异未处理时结束');await confirm();await b('确认本次盘点结果').click();
  await page.locator('#dialog-error').filter({hasText:'仍有未盘点资产或未解决差异'}).waitFor();
  await b('关闭详情').click();await detail();await b('资产办理与历史').click();await b('处理盘点差异').click();
  await f('核准保管位置').fill('测试实际仓库 C');await f('核准保管人').selectOption('');await f('核准处理结果').selectOption('working');await f('批准依据或记录编号').fill('COUNT-RESOLUTION-01');await save();
  await b('返回盘点批次').click();await b('核对并结束盘点').click();await f('结束说明').fill('实物和差异依据均已核对，盘点结束');await confirm();await b('确认本次盘点结果').click();
  await page.locator('.wf-case-intro .eyebrow').filter({hasText:'已结束'}).waitFor();await page.screenshot({path:'output/playwright/assets-inventory-closed.png'});
  await b('查看资产').click();await b('申请报废').click();await save();await b('确认报废批准').click();await f('批准依据或记录编号').fill('DISPOSAL-APPROVAL-01');await save();
  await b('登记处置完成').click();await f('已核对处置回收金额（元）').fill('100');await save();
  await page.locator('.wf-case-intro .eyebrow').filter({hasText:'已处置'}).waitFor();
  await b('关闭详情').click();await detail();await legacy('确认归档');await detail();await b('资产办理与历史').click();
  await page.locator('.wf-case-intro .eyebrow').filter({hasText:'已归档'}).waitFor();
  if(await b('申请报废').count())throw new Error('Archived asset still disposable');
  const downloadPromise=page.waitForEvent('download');await page.getByRole('link',{name:'下载资产原件',exact:true}).click();await (await downloadPromise).saveAs('output/playwright/assets-downloaded.txt');
  await page.screenshot({path:'output/playwright/assets-desktop.png'});await page.setViewportSize({width:390,height:844});
  if(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth||document.querySelector('dialog').scrollWidth>document.querySelector('dialog').clientWidth+1))throw new Error('Mobile overflow');
  await page.screenshot({path:'output/playwright/assets-mobile.png'});
  for(const key of ['Tab','Shift+Tab']){await page.keyboard.press(key);if(!await page.evaluate(()=>document.querySelector('dialog').contains(document.activeElement)))throw new Error('Dialog focus escaped');}
  await page.keyboard.press('Escape');await page.getByRole('dialog').waitFor({state:'hidden'});await page.setViewportSize({width:1366,height:950});
  if(errors.length)throw new Error(errors.join(';'));
  const rows=await page.evaluate(async()=>{const r=await fetch('/api/admin/records');return r.json();});
  const final=rows.find(r=>r.data.title===assetName);
  return {assetName,assetId:final.id,version:final.version,historyCount:final.data.asset_history.length,passed:['original','location','loan','custodian transfer','repair and reminder followup','return','inventory batch','difference blocks closure','approved resolution','inventory closure','disposal request/approval/result','archive','download','mobile','keyboard'],pageErrors:errors};
}
