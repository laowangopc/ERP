// Read-only assertions and downloads after an actual supervisor restart.
async(page)=>{
  if(page.url()!=='http://127.0.0.1:8877/')throw new Error('Dedicated amendments instance required');
  const b=name=>page.getByRole('button',{name,exact:true});
  const ids=['a64880e6-6239-4090-90f1-8d7bed0a9451','c5284c70-f212-41f0-a991-c58aad832ac9'];
  await page.setViewportSize({width:1366,height:950});await page.reload();
  await page.getByRole('button',{name:/^(登录工作台|行政事务 行)$/}).first().waitFor();
  if(await b('登录工作台').isVisible()){
    await page.getByLabel('账户密码',{exact:true}).fill('Synthetic-Test-2026!');await b('登录工作台').click();
  }
  await b('行政事务 行').click();
  for(const [index,id] of ids.entries()){
    await page.locator('[data-detail="admin:'+id+'"]').click();await b('采购明细与验收').click();
    await page.getByText('重开前的验收与归档（1 次）',{exact:true}).click();
    const download=page.waitForEvent('download');await page.getByRole('link',{name:'下载采购原件',exact:true}).click();
    await(await download).saveAs('output/playwright/amendments-restart-original-'+index+'.txt');
    await b('查看付款与财务核对').click();
    const expected=index===0?'200.00':'100.00';
    await page.getByRole('heading',{name:'净验收 '+expected+' 元 / 净付款 '+expected+' 元',exact:true}).waitFor();
    await page.getByText('财务核对已确认',{exact:true}).waitFor();
    await page.getByText('本次已按本人核准的发票例外确认：',{exact:false}).waitFor();
    if(index===1){await page.screenshot({path:'output/playwright/amendments-restart-settled.png'});await page.setViewportSize({width:390,height:844});
      if(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth||document.querySelector('dialog').scrollWidth>document.querySelector('dialog').clientWidth+1))throw new Error('Mobile overflow');
      await page.screenshot({path:'output/playwright/amendments-restart-mobile.png'});
    }
    await b('关闭详情').click();
  }
  const result=await page.evaluate(async(ids)=>{
    const values=[];
    for(const id of ids){const r=await(await fetch('/api/admin/purchases/'+id)).json();values.push({id,status:r.purchase.data.status,
      settled:r.finance.settled_current,amount:r.finance.expected,corrections:(r.purchase.data.procurement.receipt_corrections||[]).length,
      returns:r.purchase.data.procurement.returns.length,history:r.purchase.data.procurement.delivery_history.length});}
    const rows=await(await fetch('/api/admin/records')).json();
    return {purchases:values,assetCount:rows.filter(r=>r.kind==='asset').length,returned:rows.filter(r=>r.data.status==='returned_to_supplier').length};
  },ids);
  if(result.purchases.some(r=>r.status!=='archived'||!r.settled||r.history!==1)||result.assetCount!==4||result.returned!==1)throw new Error(JSON.stringify(result));
  return result;
}
