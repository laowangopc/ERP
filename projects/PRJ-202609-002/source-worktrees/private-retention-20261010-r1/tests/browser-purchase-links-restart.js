// Read-back after stopping and restarting the same isolated instance.
async(page)=>{
  if(page.url()!=='http://127.0.0.1:8874/')throw new Error('Dedicated instance required');
  const errors=[];page.on('pageerror',e=>errors.push(e.message));
  const b=name=>page.getByRole('button',{name,exact:true});
  await page.setViewportSize({width:1366,height:950});await b('行政事务 行').click();
  await page.locator('.record').filter({hasText:'测试办公物品'}).getByRole('button',{name:'查看办理',exact:true}).click();await b('采购明细与验收').click();
  const detail=await page.evaluate(async()=>{const rows=await(await fetch('/api/admin/records')).json();const p=rows.find(r=>r.kind==='purchase');return(await fetch('/api/admin/purchases/'+p.id)).json();});
  const p=detail.purchase.data.procurement;
  if(detail.purchase.version!==11||p.references.length!==3||p.references.filter(r=>r.status==='active').length!==2||detail.reference_checks.some(c=>!c.current)||detail.reference_checks.length!==2||p.financial_status!=='pending')throw new Error('Persistent references differ after restart');
  await page.getByRole('heading',{name:'合同与财务发票',exact:true}).evaluate(el=>{document.querySelector('dialog').scrollTop+=el.getBoundingClientRect().top-document.querySelector('dialog').getBoundingClientRect().top-100;});
  await page.screenshot({path:'output/playwright/purchase-links-restart-desktop.png'});
  await page.setViewportSize({width:390,height:844});
  await page.getByRole('heading',{name:'合同与财务发票',exact:true}).evaluate(el=>{document.querySelector('dialog').scrollTop+=el.getBoundingClientRect().top-document.querySelector('dialog').getBoundingClientRect().top-100;});
  if(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth||document.querySelector('dialog').scrollWidth>document.querySelector('dialog').clientWidth+1))throw new Error('Mobile overflow');
  await page.screenshot({path:'output/playwright/purchase-links-restart-mobile.png'});
  const download=page.waitForEvent('download');await page.getByRole('link',{name:'下载采购原件',exact:true}).click();await(await download).saveAs('output/playwright/purchase-links-restart-original.txt');
  await b('关联合同或发票').click();await page.getByLabel('来源类型',{exact:true}).selectOption('receipt');await b('查找可关联记录').click();await page.getByText('已全部分配',{exact:true}).waitFor();
  if(await b('选择此来源').count())throw new Error('Allocated invoice incorrectly selectable');
  await page.getByLabel('名称、对方或编号（选填）',{exact:true}).fill('不存在的虚构编号');await b('查找可关联记录').click();await page.getByText('没有符合条件的记录，请检查来源状态或换个关键词。',{exact:true}).waitFor();
  if(errors.length)throw new Error(errors.join(';'));
  return {id:detail.purchase.id,version:detail.purchase.version,history:p.references.length,active:detail.reference_checks.length,originalDownload:true,searchAndAllocation:true,pageErrors:errors};
}
