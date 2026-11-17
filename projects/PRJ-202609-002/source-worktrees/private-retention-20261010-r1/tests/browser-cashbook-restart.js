// Read-only business verification after an actual supervisor restart.
async(page)=>{
  if(page.url()!=='http://127.0.0.1:8875/')throw new Error('Dedicated cashbook instance required');
  await page.setViewportSize({width:1366,height:950});
  const b=name=>page.getByRole('button',{name,exact:true});
  if(await b('关闭详情').isVisible())await b('关闭详情').click();
  await b('行政事务 行').click();
  await page.locator('.record').filter({hasText:'测试办公物品'}).getByRole('button',{name:'查看办理',exact:true}).click();
  await b('采购明细与验收').click();await b('查看付款与财务核对').click();
  await page.getByRole('heading',{name:'净验收 200.00 元 / 净付款 200.00 元',exact:true}).waitFor();
  await page.getByText('财务核对已确认',{exact:true}).waitFor();
  await page.setViewportSize({width:390,height:844});
  if(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth||document.querySelector('dialog').scrollWidth>document.querySelector('dialog').clientWidth+1))throw new Error('Mobile overflow');
  await page.screenshot({path:'output/playwright/cashbook-restart-mobile.png'});
  await page.locator('.wf-material').filter({hasText:'TEST-UI-REFUND-01'}).getByRole('button',{name:'核对收付款',exact:true}).click();
  await page.getByText('查看更正前后事实（1 次）',{exact:true}).click();await page.getByText('查看更正前后事实（1 次）',{exact:true}).scrollIntoViewIfNeeded();
  const download=page.waitForEvent('download');await page.getByRole('link',{name:'测试银行凭据.txt',exact:true}).click();await(await download).saveAs('output/playwright/cashbook-restored-original.txt');
  await page.setViewportSize({width:1366,height:950});await page.screenshot({path:'output/playwright/cashbook-restart-correction.png'});
  await b('关闭详情').click();await b('财务票据 票').click();await b('收付款记录与采购核对').click();await b('登记收付款').click();
  if(await page.getByLabel('原收付款',{exact:true}).isVisible())throw new Error('Non-refund parent must be hidden');
  await b('关闭详情').click();
  const result=await page.evaluate(async()=>{
    const entries=await(await fetch('/api/finance-operations/entries')).json();
    const rows=await(await fetch('/api/admin/records')).json(),p=rows.find(r=>r.kind==='purchase');
    const check=await(await fetch('/api/finance-operations/purchases/'+p.id)).json();
    return {entries:entries.length,confirmed:entries.every(r=>r.data.status==='confirmed'),status:p.data.status,settled:check.settled_current,netPaid:check.net_paid,
      corrections:entries.reduce((n,r)=>n+(r.data.corrections||[]).length,0),reconciliations:p.data.procurement.reconciliation_history.length};
  });
  if(result.entries!==2||!result.confirmed||result.status!=='archived'||!result.settled||result.netPaid!=='200.00'||result.corrections!==1||result.reconciliations!==1)throw new Error(JSON.stringify(result));
  return result;
}
