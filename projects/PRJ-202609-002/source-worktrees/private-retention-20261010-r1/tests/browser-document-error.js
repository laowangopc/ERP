// Playwright CLI run-code, after login on the observed synthetic legal page.
async (page) => {
  if (!/^http:\/\/127\.0\.0\.1:\d+\/$/.test(page.url())) throw new Error('Explicit local QA tab required');
  if (await page.getByRole('button', {name:'关闭详情', exact:true}).isVisible()) await page.getByRole('button', {name:'关闭详情', exact:true}).click();
  await page.getByRole('button', {name:'新增合同', exact:true}).click();
  // This known, non-sensitive test source is deliberately unsupported (.js).
  await page.getByLabel('或选择测试合同文件', {exact:true}).setInputFiles('Z:/mingshu/01-研发与技术负责人/项目/PRJ-202609-002/integration/tests/browser-document-error.js');
  await page.getByText('文件尚未导入，请重新选择，或点击“改为粘贴文本”。', {exact:true}).waitFor();
  if (!await page.getByText('请选择不超过 4 MB 的 PDF，或不超过 300 KB 的 TXT、普通 DOCX。', {exact:true}).isVisible()) throw new Error('Missing actionable error');
  await page.getByRole('button', {name:'改为粘贴文本', exact:true}).click();
  if (!await page.getByLabel('测试合同文本', {exact:true}).isEditable()) throw new Error('Text recovery failed');
  if (await page.locator('#dialog-error').textContent()) throw new Error('Error did not clear');
  await page.getByRole('button', {name:'填入测试示例', exact:true}).click();
  if (!await page.getByLabel('测试合同文本', {exact:true}).inputValue()) throw new Error('Sample recovery failed');
  const horizontalOverflow = await page.locator('#detail').evaluate(el=>el.scrollWidth > el.clientWidth + 1);
  if (horizontalOverflow) throw new Error('Narrow dialog overflows horizontally');
  await page.getByRole('button', {name:'关闭详情', exact:true}).click();
  return {status:'PASS',checks:['unsupported file rejected','switch to text recovers','sample editable','no horizontal dialog overflow']};
}
