async page => {
  if (await page.getByRole('dialog').count()) {
    await page.getByRole('button', {name:'关闭详情'}).click();
  }
  await page.getByRole('button', {name:'合同法务 合'}).click();
  const oldText = '【测试资料】\n合同名称：版本差异测试\n对方：测试公司甲\n金额：200.00\n履约日期：2026-09-30\n履约事项：按原版交付';
  const newText = oldText + '\n付款：验收后十日内结算。\n新增审计配合义务。';
  await page.getByRole('button', {name:'新增合同'}).click();
  await page.getByRole('textbox', {name:'合同文本'}).fill(oldText);
  await page.getByRole('checkbox', {name:'我确认这里只填写测试资料，不含真实人员或合同信息。'}).check();
  await page.getByRole('button', {name:'保存并核对', exact:true}).click();
  await page.getByRole('dialog').waitFor({state:'hidden'});
  await page.getByRole('button', {name:'查看办理', exact:true}).first().click();
  await page.getByRole('checkbox', {name:'我已核对以上内容，确认记录本次操作。'}).check();
  await page.getByRole('button', {name:'确认合同信息'}).click();
  await page.getByRole('dialog').waitFor({state:'hidden'});

  await page.getByRole('button', {name:'查看办理', exact:true}).first().click();
  await page.getByRole('button', {name:'导入新版本'}).click();
  await page.getByRole('textbox', {name:'合同文本'}).fill(newText);
  await page.getByRole('checkbox', {name:'我确认这里只填写测试资料，不含真实人员或合同信息。'}).check();
  await page.getByRole('button', {name:'保存并核对', exact:true}).click();
  await page.getByRole('dialog').waitFor({state:'hidden'});
  await page.getByRole('button', {name:'查看办理', exact:true}).first().click();
  await page.getByRole('checkbox', {name:'我已核对以上内容，确认记录本次操作。'}).check();
  await page.getByRole('button', {name:'确认合同信息'}).click();
  await page.getByRole('dialog').waitFor({state:'hidden'});

  await page.getByRole('button', {name:'查看办理', exact:true}).first().click();
  await page.getByRole('button', {name:'查看履约清单'}).click();
  const card = page.locator('section[aria-label="合同版本差异审阅"]');
  await card.getByText('版本差异审阅', {exact:true}).waitFor();
  if (await card.locator('article').count() < 1) throw new Error('revision hunk missing');
  if (await card.getByText('新增审计配合义务。', {exact:false}).count() < 1) throw new Error('revision evidence missing');
  const overall = card.locator('#legal-revision-review');
  if (!(await overall.locator('option[value="accepted"]').isDisabled())) throw new Error('unreviewed changes must block overall acceptance');
  const changes = card.locator('form.legal-clause-review');
  const changeCount = await changes.count();
  if (changeCount < 1) throw new Error('independent clause/fragment opinions missing');
  await card.getByText('正文没有可靠的唯一条款编号', {exact:false}).waitFor();
  for (let i = 0; i < changeCount; i++) {
    const item = changes.nth(i);
    await item.locator('select[name="disposition"]').selectOption('accepted');
    await item.getByRole('textbox', {name:'本项说明', exact:true}).fill('已对照双方测试原文完整核对本处变更。');
    await item.locator('[name="confirmed"]').check();
    await item.getByRole('button', {name:'保存本项意见', exact:true}).click();
    await card.getByText(`${i + 1} / ${changeCount} 处已记录明确意见`, {exact:true}).waitFor();
  }
  if (await overall.locator('option[value="accepted"]').isDisabled()) throw new Error('accepted item opinions must enable explicit overall acceptance');
  await overall.locator('select[name="disposition"]').selectOption('accepted');
  await overall.getByRole('textbox', {name:'总体处理说明', exact:true}).fill('已对照上一版、当前版原件，逐项接受本次修订。');
  await overall.locator('[name="confirmed"]').check();
  await overall.getByRole('button', {name:'保存总体处理', exact:true}).click();
  await page.getByText('总体处理已保存；签署仍须按实际办理结果登记。', {exact:true}).waitFor();
  const status = await card.locator('.wf-step-heading .status').first().innerText();
  if (status !== '已核对并接受当前版本') throw new Error('revision review status: ' + status);
  await card.getByText('接受修订不代表已签署合同。', {exact:false}).waitFor();
  console.log('PASS local contract revision diff, independent source opinions and explicit overall disposition; not signing');
}
