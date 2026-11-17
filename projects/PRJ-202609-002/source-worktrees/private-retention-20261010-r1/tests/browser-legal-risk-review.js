async (page) => {
  await page.getByRole('button', {name:'合同法务 合'}).click();
  await page.getByRole('button', {name:'新增合同'}).click();
  await page.getByRole('textbox', {name:'合同文本'}).fill(
    '【测试资料】\n合同名称：风险线索测试\n对方：测试公司甲\n金额：200.00\n履约日期：2026-09-30\n履约事项：付款与交付\n付款：验收后付款。\n违约金：逾期按约定处理。\n争议提交仲裁。'
  );
  await page.getByRole('checkbox', {name:'我确认这里只填写测试资料，不含真实人员或合同信息。'}).check();
  await page.getByRole('button', {name:'保存并核对', exact:true}).click();
  await page.getByRole('dialog').waitFor({state:'hidden'});
  await page.getByRole('button', {name:'查看办理', exact:true}).first().click();
  await page.getByRole('checkbox', {name:'我已核对以上内容，确认记录本次操作。'}).check();
  await page.getByRole('button', {name:'确认合同信息'}).click();
  await page.getByRole('dialog').waitFor({state:'hidden'});
  await page.getByRole('button', {name:'查看办理', exact:true}).first().click();
  await page.getByRole('button', {name:'查看履约清单'}).click();
  const review = page.locator('section[aria-label="合同条款审阅"]');
  await review.getByText('付款与结算', {exact:true}).waitFor();
  if (await review.getByText('付款与结算', {exact:true}).count() !== 1) throw new Error('risk checklist missing');
  if (await review.locator('article').filter({hasText:'付款与结算'}).getByText(/第 \d+ 行/).count() !== 1) throw new Error('source line evidence missing');
  const candidateCount = await review.locator('select[data-risk-check]').count();
  if (candidateCount < 1) throw new Error('synthetic contract has no review candidates');
  await review.getByRole('textbox', {name:'本次审阅说明'}).fill('先验证尚未逐项选择时会阻止保存。');
  await review.locator('[name="confirmed"]').check();
  await review.getByRole('button', {name:'保存人工处理'}).click();
  await page.getByText('请为每条待核对线索选择处理结果，并填写处理说明。', {exact:true}).first().waitFor();
  for (let index = 0; index < candidateCount; index++) {
    const select = review.locator('select[data-risk-check]').nth(index);
    await select.selectOption('accepted');
    const id = await select.getAttribute('data-risk-check');
    await review.locator(`textarea[data-risk-note="${id}"]`).fill('已对照完整条款，保留线索供进一步审阅。');
  }
  await review.getByRole('textbox', {name:'本次审阅说明'}).fill('已逐项核对风险线索和原文。');
  await review.locator('[name="confirmed"]').check();
  await review.getByRole('button', {name:'保存人工处理'}).click();
  await page.getByText('条款审阅处理已保存', {exact:false}).waitFor();
  if (await review.locator(':scope > .wf-step-heading .status').innerText() !== '已逐项处理') throw new Error('risk review not saved');
  if (await review.getByText('已保留线索', {exact:true}).count() !== candidateCount) throw new Error('saved candidate statuses missing');
  console.log('PASS local contract risk checklist, source evidence and human disposition');
}
