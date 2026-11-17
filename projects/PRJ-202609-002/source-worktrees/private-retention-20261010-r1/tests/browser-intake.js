async (page) => {
  await page.getByRole('button', {name:'填入测试示例', exact:true}).click();
  await page.getByRole('checkbox', {name:'我确认这里只填写测试资料，不含真实人员或合同信息。'}).check();
  await page.getByRole('button', {name:'保存并核对', exact:true}).click();
  await page.getByRole('dialog').waitFor({state:'hidden'});
  await page.getByRole('button', {name:'查看办理', exact:true}).first().click();
  await page.getByRole('textbox', {name:'合同名称', exact:true}).waitFor();
  console.log('PASS synthetic contract intake and populated review');
}
