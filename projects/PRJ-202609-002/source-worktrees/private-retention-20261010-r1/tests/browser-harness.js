// Dedicated synthetic browser journey. The server is configured with an
// in-process controller worker; no SDK, cloud model, credentials or center
// host are touched. The native API routes and the visible approval gate are
// still exercised end to end.
async (page) => {
  const button = name => page.getByRole('button', {name, exact:true});
  await page.locator('button[data-page="agents"]').click();
  await page.locator('#harness-panel').waitFor();
  await page.locator('#harness-case').selectOption({label:'Harness 合成步骤测试'});
  await page.getByRole('checkbox', {name:'我确认让助手读取选中事项的核对信息；不填写密码或粘贴原件。'}).check();
  await button('确认并开始对话').click();
  await page.getByRole('textbox', {name:'继续问什么？', exact:true}).fill('请给出一个明确的下一步步骤建议。');
  await button('发送问题').click();
  await page.getByText('AI 步骤建议 · 尚未办理', {exact:true}).waitFor();
  await button('准备这一步的办理建议').click();
  await page.getByText('待你核对与批准', {exact:true}).waitFor();
  await page.getByLabel('核对结果说明', {exact:true}).fill('本人已核对合成事项资料，同意办理这一步。');
  await page.getByLabel('实际核对依据', {exact:true}).fill('已对照合成材料和当前流程版本，依据完整。');
  await page.getByRole('checkbox', {name:'我已对照这件事的实际资料核对，同意只办理上面这一步。'}).check();
  await button('保存依据并批准').click();
  await page.getByText('已批准，尚未核对办理结果', {exact:true}).waitFor();
  await button('确认办理这一步').click();
  await page.getByText('这一步的结果已保存', {exact:true}).waitFor();
  await page.getByText('原建议的办理回执已保留。当前事项的后续步骤请到流程办理页核对。', {exact:true}).waitFor();
  return {status:'PASS', journey:'Harness 对话建议 > 本人核对依据 > 批准 > 分离执行 > 回执保留'};
}
