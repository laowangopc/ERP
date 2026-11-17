// Run after a real stop/start and visible login on the same dedicated synthetic instance.
async(page)=>{
  if(page.url()!=='http://127.0.0.1:8874/')throw new Error('Dedicated instance required');
  const errors=[];page.on('pageerror',error=>errors.push(error.message));
  const b=name=>page.getByRole('button',{name,exact:true});await page.setViewportSize({width:1366,height:950});
  const saved=await page.evaluate(async()=>{
    const read=async path=>{const response=await fetch(path);if(!response.ok)throw new Error('Read failed');return response.json();};
    const rows=await read('/api/admin/records');
    const purchase=rows.filter(r=>r.kind==='purchase'&&r.data.code.startsWith('TEST-BUY-')).sort((a,b)=>b.data.code.localeCompare(a.data.code))[0];
    if(!purchase)throw new Error('Prior browser purchase missing');
    return {detail:await read('/api/admin/purchases/'+purchase.id),assets:rows.filter(r=>r.data.purchase_source?.purchase_id===purchase.id)};
  });
  const row=saved.detail.purchase,p=row.data.procurement;
  if(row.version!==12||row.data.status!=='received'||p.financial_status!=='pending'||p.receipts.length!==2||p.returns.length!==1||p.quotes.length!==2||p.plans.length!==1||p.history.length!==10||saved.detail.totals.accepted_value!=='200.00')throw new Error('Prior purchase facts differ');
  if(p.approval.reference!=='TEST-APPROVAL-01'||saved.assets.filter(a=>a.data.status==='available').length!==2||saved.assets.filter(a=>a.data.status==='returned_to_supplier').length!==1)throw new Error('Approval or assets lost');
  await b('行政事务 行').click();await page.locator('.record').filter({hasText:row.data.title}).getByRole('button',{name:'查看办理',exact:true}).click();await b('采购明细与验收').click();
  await page.getByText('TEST-APPROVAL-01',{exact:true}).waitFor();
  const quote=page.locator('article.record').filter({hasText:'测试供应商甲'});await quote.getByText('查看含税单价',{exact:true}).click();
  await quote.getByText('测试采购电脑：100.00 元/台 × 2',{exact:true}).waitFor();
  const downloadPromise=page.waitForEvent('download');await page.getByRole('link',{name:'下载采购原件',exact:true}).click();await (await downloadPromise).saveAs('output/playwright/purchase-restart-downloaded.txt');
  await page.locator('dialog').evaluate(el=>el.scrollTop=0);await page.screenshot({path:'output/playwright/purchase-final-desktop.png'});
  await page.setViewportSize({width:390,height:844});await page.locator('dialog').evaluate(el=>el.scrollTop=0);
  if(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth||document.querySelector('dialog').scrollWidth>document.querySelector('dialog').clientWidth+1))throw new Error('Mobile overflow');
  await page.screenshot({path:'output/playwright/purchase-final-mobile.png'});
  await page.getByRole('heading',{name:'采购批准',exact:true}).scrollIntoViewIfNeeded();await page.screenshot({path:'output/playwright/purchase-approval-mobile.png'});
  for(const key of ['Tab','Shift+Tab']){await page.keyboard.press(key);if(!await page.evaluate(()=>document.querySelector('dialog').contains(document.activeElement)))throw new Error('Dialog focus escaped');}
  await page.setViewportSize({width:1366,height:950});
  const returned=saved.assets.find(a=>a.data.status==='returned_to_supplier');
  await b('查看资产 '+returned.data.code).click();await page.getByRole('heading',{name:'退回供应商',exact:true}).waitFor();await b('查看采购与验收依据').click();
  await page.getByText('到货验收已结束，采购尚未财务结清。合同、票据、付款或退款仍需继续核对，不能据此归档为全部办结。',{exact:true}).waitFor();
  await page.keyboard.press('Escape');await page.getByRole('dialog').waitFor({state:'hidden'});
  // New draft only: removing a middle row and adding another must not duplicate its identifier.
  await b('新增行政申请').click();await page.getByLabel('事项类型',{exact:true}).selectOption('purchase');
  const code='TEST-EDIT-'+Date.now(),title='测试多明细采购编辑';await page.getByLabel('事项编号',{exact:true}).fill(code);await page.getByLabel('事项名称',{exact:true}).fill(title);await page.getByLabel('申请金额（元，无金额填 0）',{exact:true}).fill('1');await page.getByLabel('申请说明',{exact:true}).fill('虚构编辑验证');
  await page.getByRole('checkbox',{name:'我确认这里只填写测试资料，不含真实人员或合同信息。'}).check();await b('保存申请').click();await page.getByRole('dialog').waitFor({state:'hidden'});
  await page.locator('.record').filter({hasText:title}).getByRole('button',{name:'查看办理',exact:true}).click();await b('采购明细与验收').click();await b('上传采购依据').click();await page.getByLabel('采购原件',{exact:true}).setInputFiles('output/playwright/purchase-evidence.txt');await page.getByLabel('上传说明',{exact:true}).fill('虚构编辑依据');await b('保存采购原件').click();await b('填写采购需求').click();
  await b('增加采购明细').click();await b('增加采购明细').click();await page.locator('.purchase-plan-line').nth(1).getByRole('button',{name:'移除此明细',exact:true}).click();await b('增加采购明细').click();
  const lineIds=await page.locator('.purchase-plan-line [name=line_id]').evaluateAll(inputs=>inputs.map(i=>i.value));
  if(lineIds.length!==3||new Set(lineIds).size!==3)throw new Error('Duplicate new line identifier');
  await page.keyboard.press('Escape');await page.getByRole('dialog').waitFor({state:'hidden'});
  if(errors.length)throw new Error(errors.join(';'));
  return {purchaseId:row.id,version:row.version,historyCount:p.history.length,status:row.data.status,financialStatus:p.financial_status,total:saved.detail.totals.accepted_value,receipts:p.receipts.length,returns:p.returns.length,assetStatuses:saved.assets.map(a=>a.data.status),lineIds,pageErrors:errors};
}
