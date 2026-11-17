// Run with playwright-cli after the correction journey, against virtual data only.
async(page)=>{
  if(page.url()!=='http://127.0.0.1:8877/')throw new Error('Dedicated amendments instance required');
  const id='c5284c70-f212-41f0-a991-c58aad832ac9',cashId='b73ef61d-4b01-43c5-9f72-32e5fbafdf68';
  const errors=[];page.on('pageerror',e=>errors.push(e.message));
  const b=name=>page.getByRole('button',{name,exact:true}),f=name=>page.getByLabel(name,{exact:true});
  const common=async(original='采购依据.txt')=>{
    await f('办理说明').fill('虚构实际退货与退款已在线下核对');
    await page.getByRole('checkbox',{name:original,exact:true}).check();
    await page.getByRole('checkbox',{name:'我已核对以上内容，确认记录本次操作。',exact:true}).check();
  };
  const save=async()=>{await common();await b('核对并保存采购办理').click();await b('查看付款与财务核对').waitFor();};
  await page.setViewportSize({width:1366,height:950});await b('关闭详情').click();await b('行政事务 行').click();
  await page.locator('[data-detail="admin:'+id+'"]').click();await b('采购明细与验收').click();
  await b('重新办理验收与退货').click();await f('本人核准的重开依据').fill('TEST-LATE-RETURN-APPROVED');await common();await b('确认重新办理验收').click();
  await b('登记已退货').click();await f('实际退货凭据编号').fill('TEST-LATE-RETURN-01');await f('本次退货数量').fill('1');
  await page.locator('[name=asset_ids]').first().check();await save();
  await b('登记取消未交数量').click();await f('取消余量批准依据').fill('TEST-APPROVED-NO-REPLACEMENT');await f('本次取消数量').fill('1');await save();
  await b('结束到货验收').click();await save();await b('查看付款与财务核对').click();
  await page.getByRole('heading',{name:'净验收 100.00 元 / 净付款 200.00 元',exact:true}).waitFor();
  await page.getByText('净付款与净验收金额不一致，请核对部分付款、退款和收退货。',{exact:true}).waitFor();
  await page.screenshot({path:'output/playwright/amendments-return-difference.png'});
  await b('前往收付款台账').click();await b('登记收付款').click();await f('资金方向').selectOption('refund_in');await f('原收付款').selectOption(cashId);
  await f('账户别名').fill('测试退款账户');await f('流水编号').fill('TEST-LATE-REFUND-01');await f('收付款对方').fill('测试供应商甲');
  await f('实际金额（元）').fill('100');await f('业务用途').fill('虚构采购归档后退货的退款');
  await page.getByRole('checkbox',{name:'我确认这里只填写测试资料，不含真实人员或合同信息。',exact:true}).check();
  await b('保存待核对记录').click();await b('上传收付款凭据').click();
  await f('收付款原件').setInputFiles('D:/CodexRuntime/function-agents-integration/amendments-browser-20260921-01/测试退货退款凭据.txt');
  await f('凭据说明').fill('虚构供应商退货退款回单');await b('保存收付款凭据').click();await b('确认资金事实').click();
  await common('测试退货退款凭据.txt');await b('核对并保存资金办理').click();await b('分配到采购').click();
  await f('目标采购').selectOption(id);await f('本次分配金额（元）').fill('100');await common('测试退货退款凭据.txt');await b('核对并保存资金办理').click();
  await b('查看采购财务核对').click();await b('确认本次财务核对').click();
  await f('发票差额或无票例外依据').fill('虚构无票核准，非税务结论');await f('无需合同或合同不足的例外依据').fill('虚构小额采购无需合同已核准');
  await common();await b('核对并保存资金办理').click();await b('查看采购办理').click();await b('归档已核对采购').click();await save();
  await b('查看付款与财务核对').click();await page.getByRole('heading',{name:'净验收 100.00 元 / 净付款 100.00 元',exact:true}).waitFor();
  await page.getByText('财务核对已确认',{exact:true}).waitFor();await page.screenshot({path:'output/playwright/amendments-refund-settled.png'});
  const result=await page.evaluate(async(id)=>{
    const detail=await(await fetch('/api/admin/purchases/'+id)).json(),p=detail.purchase.data.procurement;
    const assets=await(await fetch('/api/admin/records')).json();
    return {status:detail.purchase.data.status,expected:detail.finance.expected,paid:detail.finance.net_paid,settled:detail.finance.settled_current,
      returns:p.returns.length,corrections:(p.receipt_corrections||[]).length,history:p.delivery_history.length,
      returnedAssets:assets.filter(r=>r.kind==='asset'&&r.data.status==='returned_to_supplier').length};
  },id);
  if(result.status!=='archived'||!result.settled||result.expected!=='100.00'||result.paid!=='100.00'||result.returns!==1||result.corrections!==0||result.returnedAssets!==1||errors.length)throw new Error(JSON.stringify({result,errors}));
  return {...result,pageErrors:errors};
}
