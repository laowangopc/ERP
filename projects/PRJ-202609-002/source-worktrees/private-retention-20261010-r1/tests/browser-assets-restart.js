// Run after a real stop/start and visible re-login on the same isolated data directory.
async(page)=>{
  if(page.url()!=='http://127.0.0.1:8874/')throw new Error('Dedicated instance required');
  const b=n=>page.getByRole('button',{name:n,exact:true});await page.setViewportSize({width:1366,height:950});await page.reload();
  const saved=await page.evaluate(async()=>{
    const read=async path=>{const response=await fetch(path);if(!response.ok)throw new Error('Read failed');return response.json();};
    return {assets:await read('/api/admin/records'),inventories:await read('/api/admin/assets/inventories'),reminders:await read('/api/reminders/admin')};
  });
  const row=saved.assets.filter(r=>r.kind==='asset'&&r.data.code.startsWith('TEST-ASSET-')).sort((a,b)=>b.data.code.localeCompare(a.data.code))[0];
  if(!row||row.data.status!=='archived'||row.data.asset_history.length!==13||row.data.disposal.status!=='completed'||row.data.disposal.recovery_amount!=='100')throw new Error('Asset facts lost');
  const inventory=saved.inventories.find(r=>r.data.items[row.id]);
  if(!inventory||inventory.data.status!=='closed'||inventory.data.items[row.id].initial.location!=='测试办公室 B'||inventory.data.items[row.id].final.location!=='测试实际仓库 C')throw new Error('Inventory or difference history lost');
  if(!saved.reminders.some(r=>r.data.case_id===row.id&&r.data.history.some(h=>h.note==='虚构维修结果已收到，等待登记验收')))throw new Error('Followup lost');
  if(saved.reminders.some(r=>[row.id,inventory.id].includes(r.data.case_id)&&r.data.status==='open'))throw new Error('Finished work reminded again');
  await b('行政事务 行').click();await page.locator('.record').filter({hasText:row.data.title}).getByRole('button',{name:'查看办理'}).click();await b('资产办理与历史').click();
  await page.getByText('已退出使用，无在用保管人 · 处置前状况：正常',{exact:true}).waitFor();
  const downloadPromise=page.waitForEvent('download');await page.getByRole('link',{name:'下载资产原件',exact:true}).click();await (await downloadPromise).saveAs('output/playwright/assets-restart-downloaded.txt');
  await page.screenshot({path:'output/playwright/assets-final-desktop.png'});await page.setViewportSize({width:390,height:844});
  if(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth||document.querySelector('dialog').scrollWidth>document.querySelector('dialog').clientWidth+1))throw new Error('Mobile overflow');
  await page.screenshot({path:'output/playwright/assets-final-mobile.png'});await page.keyboard.press('Escape');await page.getByRole('dialog').waitFor({state:'hidden'});await page.setViewportSize({width:1366,height:950});
  await b('资产盘点').click();await page.locator('.record').filter({hasText:inventory.data.title}).getByRole('button',{name:'打开盘点'}).click();
  await page.locator('.wf-case-intro .eyebrow').filter({hasText:'已结束'}).waitFor();
  await page.getByText('盘点记录与依据',{exact:true}).click();
  const history=page.locator('details[open]');
  if(!(await history.innerText()).includes('测试办公室 B')||!(await history.innerText()).includes('测试实际仓库 C')||!(await history.innerText()).includes('批准依据'))throw new Error('Visible inventory evidence incomplete');
  if(await history.getByRole('link',{name:'盘点依据 1',exact:true}).count()!==1||await history.getByRole('link',{name:'处理依据 1',exact:true}).count()!==1)throw new Error('Inventory evidence links missing');
  // Rendering regression only: emulate a newer unresolved issue in the list response.
  // No server data is changed; the closed batch must use its own frozen resolution.
  await page.route('**/api/admin/records',async route=>{
    const response=await route.fetch(),rows=await response.json();
    rows.find(r=>r.id===row.id).data.inventory_issue={status:'open',inventory_id:'later-inventory'};
    await route.fulfill({response,json:rows});
  });
  try{await page.evaluate(async id=>AssetUI.openFromReminder(id),inventory.id);}
  finally{await page.unroute('**/api/admin/records');}
  await page.getByText('差异已有处理记录',{exact:true}).waitFor();
  if(await page.getByText('发现差异，待处理',{exact:true}).count())throw new Error('Old batch borrowed a later issue');
  await page.getByText('盘点记录与依据',{exact:true}).click();
  await page.screenshot({path:'output/playwright/assets-restart-inventory.png'});
  await page.setViewportSize({width:390,height:844});
  if(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth||document.querySelector('dialog').scrollWidth>document.querySelector('dialog').clientWidth+1))throw new Error('Inventory mobile overflow');
  await page.screenshot({path:'output/playwright/assets-inventory-mobile.png'});
  await page.keyboard.press('Escape');await page.getByRole('dialog').waitFor({state:'hidden'});
  return {assetId:row.id,version:row.version,historyCount:row.data.asset_history.length,inventoryId:inventory.id,inventoryVersion:inventory.version,passed:['archived asset persisted','13 historical events','disposal facts retained','original download','inventory initial/observed/resolved facts','reminder followup and closure','mobile layout']};
}
