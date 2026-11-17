// CLI run-code on a fresh synthetic instance, no desktop or user profile.
async (page) => {
  const target = page.url().match(/^http:\/\/127\.0\.0\.1:\d+/);
  if(!target) throw new Error('Explicit local test tab required');
  await page.goto(target[0] + '/');
  await page.getByRole('textbox',{name:'账户密码',exact:true}).fill('Synthetic-Test-2026!');
  await page.getByRole('button',{name:'登录工作台',exact:true}).click();
  await page.getByRole('button',{name:'合同法务 合',exact:true}).click();
  await page.getByRole('button',{name:'新增合同',exact:true}).click();
  return {status:'PASS',step:'fresh browser login and intake form'};
}
