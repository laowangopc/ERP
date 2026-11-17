// CLI browser journey: seeded fictional native invoice and confirmed contract.
async(page)=>{
  if(page.url()!=='http://127.0.0.1:8874/')throw new Error('Dedicated instance required');
  const errors=[];page.on('pageerror',e=>errors.push(e.message));
  const b=name=>page.getByRole('button',{name,exact:true}),f=name=>page.getByLabel(name,{exact:true});
  const common=async()=>{await f('办理说明').fill('虚构采购来源已人工核对');await page.getByRole('checkbox',{name:'采购依据.txt',exact:true}).check();await page.getByRole('checkbox',{name:'我已核对以上内容，确认记录本次操作。'}).check();};
  const save=async()=>{await common();await b('核对并保存采购办理').click();await page.locator('.wf-case-intro').waitFor();};
  const open=async()=>{await b('行政事务 行').click();await page.locator('.record').filter({hasText:'测试办公物品'}).getByRole('button',{name:'查看办理',exact:true}).click();await b('采购明细与验收').click();};
  const select=async(kind)=>{await b('关联合同或发票').click();await f('来源类型').selectOption(kind);await b('查找可关联记录').click();await b('选择此来源').click();};
  await page.setViewportSize({width:1366,height:950});await open();
  await select('contract');await save();await select('receipt');await save();
  let refs=page.locator('.purchase-references .wf-material');if(await refs.count()!==2)throw new Error('Two source links required');
  await refs.nth(0).getByRole('button',{name:'查看来源记录',exact:true}).click();await b('调整提醒日期').click();
  await f('新的提醒日期').fill('2026-09-26');await f('调整原因').fill('虚构跟进日期改变，检验旧关联失效');await b('调整提醒日期').click();await page.getByRole('dialog').waitFor({state:'hidden'});
  await open();await page.getByText('来源记录已变化，请打开原记录核对后重新关联。',{exact:true}).waitFor();
  await page.locator('.purchase-references').scrollIntoViewIfNeeded();await page.screenshot({path:'output/playwright/purchase-links-stale.png'});
  await refs.nth(0).getByRole('button',{name:'解除这条关联',exact:true}).click();await save();await select('contract');await save();
  await page.getByText('已解除关联，历史保留',{exact:true}).waitFor();
  await refs.nth(1).getByRole('button',{name:'查看来源记录',exact:true}).click();await page.getByText('财务工作台尚未启动。请启动后按发票号核对原记录。',{exact:true}).waitFor();await b('关闭详情').click();await open();
  await page.locator('.purchase-references').scrollIntoViewIfNeeded();await page.screenshot({path:'output/playwright/purchase-links-desktop.png'});
  await page.setViewportSize({width:390,height:844});await page.locator('.purchase-references').scrollIntoViewIfNeeded();
  if(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth||document.querySelector('dialog').scrollWidth>document.querySelector('dialog').clientWidth+1))throw new Error('Mobile overflow');
  await page.screenshot({path:'output/playwright/purchase-links-mobile.png'});
  for(const key of ['Tab','Shift+Tab']){await page.keyboard.press(key);if(!await page.evaluate(()=>document.querySelector('dialog').contains(document.activeElement)))throw new Error('Dialog focus escaped');}
  const download=page.waitForEvent('download');await page.getByRole('link',{name:'下载采购原件',exact:true}).click();await(await download).saveAs('output/playwright/purchase-links-original.txt');
  const result=await page.evaluate(async()=>{const rows=await(await fetch('/api/admin/records')).json();const purchase=rows.find(r=>r.kind==='purchase');return(await fetch('/api/admin/purchases/'+purchase.id)).json();});
  if(result.reference_checks.length!==2||!result.reference_checks.every(c=>c.current)||result.purchase.data.procurement.references.length!==3||result.purchase.data.procurement.financial_status!=='pending')throw new Error('Reference state differs');
  if(errors.length)throw new Error(errors.join(';'));
  return {id:result.purchase.id,version:result.purchase.version,active:2,history:3,financialStatus:'pending',sourceChangesDetected:true,sourceNavigation:true,financeOfflineExplained:true,pageErrors:errors};
}
