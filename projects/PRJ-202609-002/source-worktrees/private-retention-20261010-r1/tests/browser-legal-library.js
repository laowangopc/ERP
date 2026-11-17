// Playwright CLI run-code against a fresh synthetic instance.
// No API mutations: every library write is performed through visible forms.
async page => {
  const synthetic = page.getByRole('checkbox', {name:'我确认这里只填写测试资料，不含真实人员或合同信息。'});
  const confirm = page.getByRole('checkbox', {name:'我已核对以上内容，确认记录本次操作。'});
  await page.getByRole('textbox', {name:'账户密码'}).fill('Synthetic-Library-2026!');
  await page.getByRole('button', {name:'登录工作台'}).click();
  await page.getByRole('button', {name:'合同法务 合'}).click();
  await page.getByRole('button', {name:'合同模板与标准条款'}).click();
  await page.getByRole('button', {name:'新建标准条款'}).click();
  await page.getByRole('textbox', {name:'编号'}).fill('TEST-C01');
  await page.getByRole('textbox', {name:'分类'}).fill('办公服务');
  await page.getByRole('textbox', {name:'名称'}).fill('测试保密条款');
  await page.getByRole('textbox', {name:'适用范围'}).fill('仅用于测试服务合同');
  await page.getByRole('textbox', {name:'适用条件（每行一条，至少一条）'}).fill('双方已核对范围');
  await page.getByRole('textbox', {name:'模板或条款正文'}).fill('【测试资料】双方对测试服务资料保密，不用于真实交易。');
  await page.getByRole('textbox', {name:'来源和编制说明'}).fill('根据测试版内部样本人工录入');
  await synthetic.check();
  await page.getByRole('button', {name:'新建标准条款'}).click();
  await page.getByRole('button', {name:'核对并启用'}).click();
  await page.getByRole('textbox', {name:'本人决定说明'}).fill('本人已核对测试条款的正文和适用范围。');
  await confirm.check();
  await page.getByRole('button', {name:'启用当前草稿'}).click();
  await page.getByText('已人工启用并保留历史版本。', {exact:false}).waitFor();
  await page.getByRole('button', {name:'返回模板库'}).click();
  await page.getByRole('button', {name:'新建合同模板'}).click();
  await page.getByRole('textbox', {name:'编号'}).fill('TEST-T01');
  await page.getByRole('textbox', {name:'分类'}).fill('办公服务');
  await page.getByRole('textbox', {name:'名称'}).fill('测试服务合同模板');
  await page.getByRole('textbox', {name:'适用范围'}).fill('仅用于合成测试服务合同');
  await page.getByRole('textbox', {name:'适用条件（每行一条，至少一条）'}).fill('双方已核对交付范围');
  await page.getByRole('textbox', {name:'模板或条款正文'}).fill('【测试资料】测试服务合同主文，需由本人逐条核对。');
  await page.getByRole('textbox', {name:'来源和编制说明'}).fill('根据测试版内部样本人工录入');
  await page.getByRole('checkbox', {name:'测试保密条款 · TEST-C01 第 1 版 · 现行有效'}).check();
  await synthetic.check();
  await page.getByRole('button', {name:'新建合同模板'}).click();
  await page.getByRole('button', {name:'核对并启用'}).click();
  await page.getByRole('textbox', {name:'本人决定说明'}).fill('本人已核对测试模板正文、范围和条款引用。');
  await confirm.check();
  await page.getByRole('button', {name:'启用当前草稿'}).click();
  await page.getByText('已人工启用并保留历史版本。', {exact:false}).waitFor();
  await page.getByRole('button', {name:'以此起草合同'}).click();
  const source=await page.getByRole('textbox', {name:'合同文本'}).inputValue();
  if(!source.includes('测试服务合同主文')||!source.includes('测试保密条款')||!source.includes('第 1 版')) throw new Error('template draft did not include active clause snapshot');
  if(!await page.getByText('请核对并改写占位内容', {exact:false}).count()) throw new Error('draft boundary notice missing');
  return {status:'PASS',sourceLength:source.length,scope:'synthetic visible library flow only'};
}
