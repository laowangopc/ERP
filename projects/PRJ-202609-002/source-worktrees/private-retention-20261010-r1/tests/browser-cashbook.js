// CLI browser journey. Only the new, fictional cashbook instance is permitted.
async(page)=>{
  if(page.url()!=='http://127.0.0.1:8875/')throw new Error('Dedicated cashbook instance required');
  const errors=[];page.on('pageerror',e=>errors.push(e.message));
  const b=name=>page.getByRole('button',{name,exact:true}),f=name=>page.getByLabel(name,{exact:true});
  const common=async(original='测试银行凭据.txt')=>{
    await f('办理说明').fill('虚构银行流水与采购事实已人工核对');
    await page.getByRole('checkbox',{name:original,exact:true}).check();
    await page.getByRole('checkbox',{name:'我已核对以上内容，确认记录本次操作。',exact:true}).check();
  };
  const saveCash=async()=>{await common();await b('核对并保存资金办理').click();await page.locator('.wf-case-intro').waitFor();};
  const finishCash=async()=>{
    await f('收付款原件').setInputFiles('D:/CodexRuntime/function-agents-integration/cashbook-browser-20260921-01/测试银行凭据.txt');
    await f('凭据说明').fill('虚构银行回单供集成核对');await b('保存收付款凭据').click();
    await b('确认资金事实').click();await saveCash();await b('分配到采购').click();await saveCash();
  };
  const create=async(direction,reference,amount)=>{
    await f('资金方向').selectOption(direction);
    if(direction==='refund_in')await f('原收付款').selectOption({label:'TEST-UI-PAY-01 · 测试供应商甲 · 250.00 元'});
    await f('账户别名').fill('测试经营账户');await f('流水编号').fill(reference);await f('收付款对方').fill('测试供应商甲');
    await f('实际金额（元）').fill(amount);await f('业务用途').fill('虚构采购付款及退回差额');
    await page.getByRole('checkbox',{name:'我确认这里只填写测试资料，不含真实人员或合同信息。',exact:true}).check();
    await b('保存待核对记录').click();await b('上传收付款凭据').click();
    await finishCash();
  };
  await page.setViewportSize({width:1366,height:950});
  if(await f('收付款原件').isVisible())await finishCash();else await create('payment','TEST-UI-PAY-01','250');
  await b('查看采购财务核对').click();
  await page.getByText('净付款与净验收金额不一致，请核对部分付款、退款和收退货。',{exact:true}).waitFor();
  await page.screenshot({path:'output/playwright/cashbook-difference.png'});
  await b('前往收付款台账').click();await b('登记收付款').click();await create('refund_in','TEST-UI-REFUND-01','50');
  await b('查看采购财务核对').click();await page.getByRole('heading',{name:'净验收 200.00 元 / 净付款 200.00 元',exact:true}).waitFor();
  await b('确认本次财务核对').click();await common('采购依据.txt');await b('核对并保存资金办理').click();
  await page.getByText('财务核对已确认',{exact:true}).waitFor();await b('查看采购办理').click();await b('归档已核对采购').click();
  await common('采购依据.txt');await b('核对并保存采购办理').click();await b('查看付款与财务核对').waitFor();
  await page.screenshot({path:'output/playwright/cashbook-archived.png'});
  await b('查看付款与财务核对').click();await b('重开财务核对').click();await common('采购依据.txt');await b('核对并保存资金办理').click();
  await page.locator('.wf-material').filter({hasText:'TEST-UI-REFUND-01'}).getByRole('button',{name:'核对收付款',exact:true}).click();
  await b('解除这笔分配').click();await saveCash();await b('更正作废登记').click();await saveCash();
  await b('更正后重新登记').click();await f('业务用途').fill('虚构更正退款用途，金额保持五十元');await common();await b('保存更正并重新核对').click();
  await b('确认资金事实').click();await saveCash();await b('分配到采购').click();await saveCash();
  await page.getByText('查看更正前后事实（1 次）',{exact:true}).click();
  await page.screenshot({path:'output/playwright/cashbook-correction.png'});
  await page.locator('.wf-material').filter({hasText:'有效'}).getByRole('button',{name:'查看采购财务核对',exact:true}).click();
  await b('确认本次财务核对').click();await common('采购依据.txt');await b('核对并保存资金办理').click();
  await b('查看采购办理').click();await b('归档已核对采购').click();await common('采购依据.txt');await b('核对并保存采购办理').click();
  await b('查看付款与财务核对').click();await page.getByRole('heading',{name:'净验收 200.00 元 / 净付款 200.00 元',exact:true}).waitFor();await page.setViewportSize({width:390,height:844});
  if(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth||document.querySelector('dialog').scrollWidth>document.querySelector('dialog').clientWidth+1))throw new Error('Mobile overflow');
  await page.screenshot({path:'output/playwright/cashbook-mobile.png'});
  for(const key of ['Tab','Shift+Tab']){await page.keyboard.press(key);if(!await page.evaluate(()=>document.querySelector('dialog').contains(document.activeElement)))throw new Error('Focus escaped dialog');}
  const result=await page.evaluate(async()=>{
    const rows=await(await fetch('/api/admin/records')).json(),p=rows.find(r=>r.kind==='purchase');
    const check=await(await fetch('/api/finance-operations/purchases/'+p.id)).json(),cash=await(await fetch('/api/finance-operations/entries')).json();
    return {purchase:p.id,status:p.data.status,netPaid:check.net_paid,settled:check.settled_current,reconciliations:p.data.procurement.reconciliation_history.length,
      cash:cash.map(r=>({id:r.id,reference:r.data.facts.reference,status:r.data.status,corrections:(r.data.corrections||[]).length}))};
  });
  if(result.status!=='archived'||result.netPaid!=='200.00'||!result.settled||result.reconciliations!==1||errors.length)throw new Error(JSON.stringify({result,errors}));
  return {...result,pageErrors:errors};
}
