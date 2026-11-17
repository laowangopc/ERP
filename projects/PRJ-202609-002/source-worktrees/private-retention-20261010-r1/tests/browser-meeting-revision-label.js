// Regression for a prefilled textarea polluting its wrapping label's text.
async (page) => {
  if(page.url()!=='http://127.0.0.1:18888/')throw new Error('Owned browser required');
  const b=name=>page.getByRole('button',{name,exact:true});
  await page.reload();await b('行政事务 行').click();await b('会议决议').click();
  await page.locator('#dialog-body .record').filter({has:page.getByText('TEST-WEB-MAT-0928',{exact:true})}).getByRole('button',{name:'查看办理',exact:true}).click();
  const rows=await (await page.request.get('http://127.0.0.1:18888/api/admin/meetings')).json();
  const row=rows.find(item=>item.data.code==='TEST-WEB-MAT-0928'),before=JSON.stringify(row);
  await b('更正纪要').click();
  const input=page.getByLabel('确认后的会议纪要',{exact:true});
  if(await input.count()!==1)throw new Error('Stable exact label missing on prefilled revision');
  if(await input.inputValue()!==row.data.minutes.text||await input.evaluate(el=>el.labels[0].textContent)!=='确认后的会议纪要')throw new Error('Revision value/label altered');
  const after=(await (await page.request.get('http://127.0.0.1:18888/api/admin/meetings')).json()).find(item=>item.id===row.id);
  if(JSON.stringify(after)!==before)throw new Error('Read-only regression changed meeting');
  await page.screenshot({path:'output/playwright/meeting-revision-label-green-20260928-01.png'});
  return {status:'PASS',id:row.id,version:row.version,labelMatches:1,minutesUnchanged:true};
}
