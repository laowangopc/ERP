// CLI run-code on a dedicated synthetic instance at port 8894.
// All changes use visible controls; no production or business API is called.
async (page) => {
  if (page.url() !== 'http://127.0.0.1:8894/') throw new Error('Dedicated synthetic browser instance required');
  const button = name => page.getByRole('button', {name, exact: true});
  const field = name => page.getByLabel(name, {exact: true});
  const dialog = page.getByRole('dialog');
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  page.on('console', message => { if (message.type() === 'error') errors.push(message.text()); });
  const stamp = Date.now();
  const templateName = '测试金额日期条件-' + stamp;
  const caseName = '测试条件变更办理-' + stamp;

  await page.reload();
  await button('流程办理 办').click();
  await button('流程模板').click();
  await button('自建模板').click();
  await field('模板编号').fill('TYPED-WEB-' + stamp);
  await field('模板名称').fill(templateName);
  await field('适用目的与范围').fill('仅以虚构金额与日期验证人工办理分支。');
  await field('步骤名称').fill('核对条件材料');
  await field('办理及完成要求').fill('人工核对金额与到期日，不执行付款。');
  await button('增加材料').click();
  await field('材料名称').fill('测试金额');
  await page.locator('[name="mk-0"]').selectOption('money');
  await button('增加材料').click();
  await field('材料名称').nth(1).fill('测试日期');
  await page.locator('[name="mk-1"]').selectOption('date');
  await page.locator('[name="swo-0"]').selectOption('all');
  await page.locator('[name="swm-0-0"]').selectOption({label: '测试金额'});
  await page.locator('[name="swc-0-0"]').selectOption('gte');
  await page.locator('[name="swv-0-0"]').fill('100.00');
  await page.locator('[name="swm-0-1"]').selectOption({label: '测试日期'});
  await page.locator('[name="swc-0-1"]').selectOption('lte');
  await page.locator('[name="swv-0-1"]').fill('2026-10-01');
  await button('保存草稿').click();
  await dialog.getByRole('heading', {name: templateName, exact: true}).waitFor();
  const saved = await dialog.innerText();
  if (!saved.includes('测试金额大于或等于“100.00”元') ||
      !saved.includes('测试日期小于或等于“2026-10-01”')) throw new Error('Typed conditions missing from template detail');
  await button('核对并启用').click();
  await field('核对说明').fill('仅启用虚构测试流程，已核对金额与日期阈值。');
  await field('我已核对以上内容，确认记录本次操作。').check();
  await dialog.getByRole('button', {name: '核对并启用', exact: true}).click();
  await dialog.getByText('已启用', {exact: false}).first().waitFor();
  await button('关闭详情').click();

  await button('办理记录').click();
  await button('新建办理').click();
  await page.locator('#wf-case-template').selectOption({label: templateName + ' · 第 1 版'});
  await field('本次事项名称').fill(caseName);
  await field('测试金额（结案前必填）').fill('120.00');
  await field('我确认这里只填写测试资料，不含真实人员或合同信息。').check();
  await button('建立办理记录').click();
  await page.locator('#dialog-body .wf-case-intro').waitFor();
  if (!(await dialog.innerText()).includes('待补条件材料')) throw new Error('Missing date has the wrong status label');
  if (await button('记录本步完成').count()) throw new Error('Unfilled date allowed completion');

  await button('补充或修改材料').click();
  await field('测试日期（结案前必填）').fill('2026-09-30');
  await field('补充或修改原因').fill('补齐虚构到期日');
  await field('我已核对以上内容，确认记录本次操作。').check();
  await button('保存材料并重新检查').click();
  await button('记录本步完成').click();
  await field('本次说明或原因').fill('已人工核对虚构金额与日期。');
  await field('办理结果依据（人工核对记录）').fill('测试记录 DEMO-TYPED-01，无真实业务。');
  await field('我已核对以上内容，确认记录本次操作。').check();
  await dialog.getByRole('button', {name: '记录本步完成', exact: true}).click();
  await page.locator('#dialog-body .wf-case-intro').waitFor();

  await button('补充或修改材料').click();
  await field('测试日期（结案前必填）').fill('2026-10-02');
  await field('补充或修改原因').fill('更正虚构到期日，需撤回旧核对。');
  await field('我已核对以上内容，确认记录本次操作。').check();
  await button('保存材料并重新检查').click();
  await page.locator('#dialog-body .wf-case-intro').waitFor();
  const current = await dialog.innerText();
  if (!current.includes('本次不适用') || !current.includes('查看此前办理记录'))
    throw new Error('Changed date did not inactivate and retain prior result');
  if (await button('记录本步完成').count()) throw new Error('Inactive step remained executable');
  await page.setViewportSize({width: 390, height: 844});
  const overflow = await page.evaluate(() => ({
    body: document.documentElement.scrollWidth > innerWidth,
    dialog: document.querySelector('dialog').scrollWidth > document.querySelector('dialog').clientWidth + 1,
  }));
  if (overflow.body || overflow.dialog) throw new Error('Mobile horizontal overflow: ' + JSON.stringify(overflow));
  await page.screenshot({path: 'output/playwright/typed-conditions-mobile.png'});
  if (errors.length) throw new Error('Browser errors: ' + errors.join('; '));
  return {status: 'PASS', templateName, caseName,
    passed: ['typed template editor', 'draft and publication', 'missing date blocks step',
      'completion after date supplied', 'date change invalidates old result', 'mobile layout'], errors};
}
