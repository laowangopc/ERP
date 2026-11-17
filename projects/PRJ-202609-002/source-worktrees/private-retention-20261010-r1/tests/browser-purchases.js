// Visible procurement journey on its dedicated synthetic instance only.
async(page)=>{
  if(page.url()!=='http://127.0.0.1:8874/')throw new Error('Dedicated instance required');
  const errors=[];page.on('pageerror',e=>errors.push(e.message));
  const b=name=>page.getByRole('button',{name,exact:true}),f=name=>page.getByLabel(name,{exact:true});
  const stamp=Date.now(),name='测试办公采购'+stamp,code='TEST-BUY-'+stamp;
  await page.setViewportSize({width:1366,height:950});await b('行政事务 行').click();await b('新增行政申请').click();
  await f('事项类型').selectOption('purchase');await f('事项编号').fill(code);await f('事项名称').fill(name);await f('申请金额（元，无金额填 0）').fill('250');await f('申请说明').fill('虚构办公采购');
  await page.getByRole('checkbox',{name:'我确认这里只填写测试资料，不含真实人员或合同信息。'}).check();await b('保存申请').click();await page.getByRole('dialog').waitFor({state:'hidden'});
  await page.locator('.record').filter({hasText:name}).getByRole('button',{name:'查看办理',exact:true}).click();await b('采购明细与验收').click();
  const intro=()=>page.locator('.wf-case-intro');const saved=async()=>{await b('核对并保存采购办理').click();await intro().waitFor();};
  const common=async()=>{await f('办理说明').fill('虚构线下办理结果已人工核对');await page.getByRole('checkbox',{name:'purchase-evidence.txt',exact:true}).check();await page.getByRole('checkbox',{name:'我已核对以上内容，确认记录本次操作。'}).check();};
  await b('上传采购依据').click();await f('采购原件').setInputFiles('output/playwright/purchase-evidence.txt');await f('上传说明').fill('虚构需求报价验收与批准依据');await b('保存采购原件').click();await intro().waitFor();
  await b('填写采购需求').click();await f('采购用途').fill('虚构办公设备更新');await f('核准预算（元）').fill('250');await f('物品或服务名称').fill('测试采购电脑');await f('规格与验收要求').fill('虚构配置，逐件核对外观与编号');await f('需求数量').fill('2');await f('计量单位').fill('台');await f('预计含税单价（元）').fill('100');await common();await saved();
  for(const [supplier,price,reference] of [['测试供应商甲','100','Q-A'],['测试供应商乙','120','Q-B']]){
    await b('登记供应商报价').click();await f('供应商名称').fill(supplier);await f('报价编号').fill(reference);await f('测试采购电脑 · 含税单价（元）').fill(price);await common();await saved();
  }
  await page.locator('article.record').filter({hasText:'测试供应商甲'}).getByRole('button',{name:'选用这份报价'}).click();await f('选用理由').fill('测试报价较低，交期已人工核对');await common();await saved();
  await b('确认采购批准').click();await f('本人批准依据或编号').fill('TEST-APPROVAL-01');await common();await saved();
  await b('登记已下单').click();await f('实际订单编号').fill('TEST-ORDER-'+stamp);await common();await saved();
  await b('结束到货验收').click();await common();await b('核对并保存采购办理').click();await page.locator('#dialog-error').filter({hasText:'仍有未交数量'}).waitFor();await b('关闭详情').click();
  const reopen=async()=>{await page.locator('.record').filter({hasText:name}).getByRole('button',{name:'查看办理',exact:true}).click();await b('采购明细与验收').click();};await reopen();
  const receive=async(count,ref)=>{
    await b('登记分批验收').click();await f('到货或验收凭据编号').fill(ref);await f('实收数量').fill(String(count));await b('填写本项资产编号和位置').click();
    const assets=page.locator('.purchase-intake-asset');for(let i=0;i<count;i++){await assets.nth(i).getByLabel('资产编号',{exact:true}).fill('TEST-REC-'+stamp+'-'+ref+'-'+i);await assets.nth(i).getByLabel('保管位置',{exact:true}).fill('测试采购仓库');}
    await common();await saved();
  };
  await receive(1,'R1');await page.screenshot({path:'output/playwright/purchase-partial.png'});
  await b('登记已退货').click();await f('实际退货凭据编号').fill('TEST-RETURN-01');await f('本次退货数量').fill('1');await page.locator('.purchase-return-line [name=asset_ids]').check();await common();await saved();
  await page.getByRole('button',{name:'查看资产 TEST-REC-'+stamp+'-R1-0',exact:true}).click();await page.getByText('已退供应商，不再作为在库可领用资产。',{exact:true}).waitFor();await b('查看采购与验收依据').click();
  await receive(2,'R2');await b('结束到货验收').click();await common();await saved();
  await page.getByText('到货验收已结束，采购尚未财务结清。合同、票据、付款或退款仍需继续核对，不能据此归档为全部办结。',{exact:true}).waitFor();
  const downloadPromise=page.waitForEvent('download');await page.getByRole('link',{name:'下载采购原件',exact:true}).click();await (await downloadPromise).saveAs('output/playwright/purchase-downloaded.txt');
  await page.screenshot({path:'output/playwright/purchase-desktop.png'});await page.setViewportSize({width:390,height:844});
  if(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth||document.querySelector('dialog').scrollWidth>document.querySelector('dialog').clientWidth+1))throw new Error('Mobile overflow');
  await page.screenshot({path:'output/playwright/purchase-mobile.png'});
  for(const key of ['Tab','Shift+Tab']){await page.keyboard.press(key);if(!await page.evaluate(()=>document.querySelector('dialog').contains(document.activeElement)))throw new Error('Dialog focus escaped');}
  await page.keyboard.press('Escape');await page.getByRole('dialog').waitFor({state:'hidden'});await page.setViewportSize({width:1366,height:950});
  const result=await page.evaluate(async code=>{const rows=await (await fetch('/api/admin/records')).json();const row=rows.find(r=>r.data.code===code);const detail=await(await fetch('/api/admin/purchases/'+row.id)).json();return {id:row.id,version:row.version,status:row.data.status,financialStatus:row.data.procurement.financial_status,total:detail.totals.accepted_value,receipts:row.data.procurement.receipts.length,returns:row.data.procurement.returns.length,assets:rows.filter(r=>r.data.purchase_source?.purchase_id===row.id).map(r=>({id:r.id,status:r.data.status}))};},code);
  if(result.status!=='received'||result.financialStatus!=='pending'||result.total!=='200.00'||result.assets.filter(a=>a.status==='available').length!==2||result.assets.filter(a=>a.status==='returned_to_supplier').length!==1)throw new Error('Final purchase/asset facts differ');
  if(errors.length)throw new Error(errors.join(';'));return {name,code,...result,pageErrors:errors};
}
