// CLI journey starts at the seeded correction purchase detail; virtual data only.
async(page)=>{
  if(page.url()!=='http://127.0.0.1:8877/')throw new Error('Dedicated amendments instance required');
  const errors=[];page.on('pageerror',e=>errors.push(e.message));
  const b=name=>page.getByRole('button',{name,exact:true}),f=name=>page.getByLabel(name,{exact:true});
  const common=async()=>{
    await f('办理说明').fill('虚构验收登记更正，已核对实物和批准依据');
    await page.getByRole('checkbox',{name:'采购依据.txt',exact:true}).check();
    await page.getByRole('checkbox',{name:'我已核对以上内容，确认记录本次操作。',exact:true}).check();
  };
  const save=async()=>{await common();await b('核对并保存采购办理').click();await b('查看付款与财务核对').waitFor();};
  await page.setViewportSize({width:1366,height:950});
  await page.getByText('TEST-101b7e03 · 已归档',{exact:true}).waitFor();
  await b('重新办理验收与退货').click();await f('本人核准的重开依据').fill('TEST-UI-AMEND-01');await common();
  await b('确认重新办理验收').click();await b('更正错误验收').click();
  await f('更正凭据编号').fill('TEST-UI-CORRECT-01');await f('本人核准的更正依据').fill('TEST-UI-APPROVED-CORRECTION');
  await f('本次更正减少数量').fill('1');await page.locator('[name=asset_ids]').first().check();await save();
  await page.getByRole('heading',{name:'验收更正记录',exact:true}).waitFor();
  await page.getByRole('heading',{name:'验收更正记录',exact:true}).scrollIntoViewIfNeeded();
  await page.screenshot({path:'output/playwright/amendments-correction-history.png'});
  await b('查看资产 TEST-PC-e26037d7').click();
  await page.getByText('原验收登记已更正，暂不能领用。请到采购办理页核对后重新登记；这不代表实际退货。',{exact:true}).waitFor();
  await b('查看采购与验收依据').click();await b('登记分批验收').click();
  await f('到货或验收凭据编号').fill('TEST-UI-REENTRY-01');await f('实收数量').fill('1');
  await b('填写本项资产编号和位置').click();await f('资产登记方式').selectOption('6e32e197-e939-4ed8-b638-ad415816fb74');
  if(await f('资产编号').inputValue()!=='TEST-PC-e26037d7')throw new Error('Reentry must keep original asset identity');
  await f('保管位置').fill('虚构更正后实物位置');await f('序列号（选填）').fill('TEST-SERIAL-CORRECTED');await save();
  await b('结束到货验收').click();await save();
  await b('查看付款与财务核对').click();await b('确认本次财务核对').click();
  await f('发票差额或无票例外依据').fill('虚构无票采购核准，非税务结论');await f('无需合同或合同不足的例外依据').fill('虚构小额采购无需合同已核准');
  await common();await b('核对并保存资金办理').click();await b('查看采购办理').click();
  await b('归档已核对采购').click();await save();
  await page.getByText('重开前的验收与归档（1 次）',{exact:true}).click();
  await page.getByText('重开前的验收与归档（1 次）',{exact:true}).scrollIntoViewIfNeeded();
  await page.screenshot({path:'output/playwright/amendments-rearchived.png'});
  await page.setViewportSize({width:390,height:844});
  if(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth||document.querySelector('dialog').scrollWidth>document.querySelector('dialog').clientWidth+1))throw new Error('Mobile overflow');
  await page.screenshot({path:'output/playwright/amendments-mobile-history.png'});
  for(const key of ['Tab','Shift+Tab']){await page.keyboard.press(key);if(!await page.evaluate(()=>document.querySelector('dialog').contains(document.activeElement)))throw new Error('Focus escaped dialog');}
  const result=await page.evaluate(async()=>{
    const rows=await(await fetch('/api/admin/records')).json(),p=rows.find(r=>r.data.code==='TEST-101b7e03');
    const detail=await(await fetch('/api/admin/purchases/'+p.id)).json(),a=rows.find(r=>r.id==='6e32e197-e939-4ed8-b638-ad415816fb74');
    return {purchase:p.id,status:p.data.status,settled:detail.finance.settled_current,net:detail.totals.accepted_value,
      correctionCount:p.data.procurement.receipt_corrections.length,returnCount:p.data.procurement.returns.length,
      history:p.data.procurement.delivery_history.length,asset:a.id,assetStatus:a.data.status,sourceHistory:a.data.source_history.length,
      assetCount:rows.filter(r=>r.kind==='asset').length};
  });
  if(result.status!=='archived'||!result.settled||result.net!=='200.00'||result.correctionCount!==1||result.returnCount!==0||result.sourceHistory!==1||result.assetCount!==4||errors.length)throw new Error(JSON.stringify({result,errors}));
  return {...result,pageErrors:errors};
}
