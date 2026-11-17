// Read-only response fixture: check legacy archive remains reachable without altering old records.
async(page)=>{
  if(page.url()!=='http://127.0.0.1:8874/')throw new Error('Dedicated synthetic instance required');
  const b=name=>page.getByRole('button',{name,exact:true});
  const original=await page.evaluate(async()=>{const response=await fetch('/api/admin/records');if(!response.ok)throw new Error('Login required');return response.json();});
  const row=original.find(r=>r.kind==='purchase'&&r.data.procurement?.financial_status==='pending');
  if(!row)throw new Error('Prior structured purchase required');
  await b('行政事务 行').click();await page.locator('.record').filter({hasText:row.data.title}).getByRole('button',{name:'查看办理',exact:true}).click();
  if(await b('确认归档').count())throw new Error('New purchase must not bypass financial closure');
  await page.keyboard.press('Escape');
  const fixture=JSON.parse(JSON.stringify(original)),legacy=fixture.find(r=>r.id===row.id);delete legacy.data.procurement;legacy.data.status='completed';
  await page.route('**/api/admin/records',route=>route.fulfill({status:200,contentType:'application/json',body:JSON.stringify(fixture)}));
  try{
    await b('行政事务 行').click();await page.locator('.record').filter({hasText:row.data.title}).getByRole('button',{name:'查看办理',exact:true}).click();
    if(await b('确认归档').count()!==1)throw new Error('Legacy completed purchase archive action disappeared');
    await page.keyboard.press('Escape');
  }finally{await page.unroute('**/api/admin/records');}
  const unchanged=await page.evaluate(async()=>await(await fetch('/api/admin/records')).json());
  if(JSON.stringify(unchanged)!==JSON.stringify(original))throw new Error('Read-only fixture changed persisted data');
  return {legacyArchiveVisible:true,structuredArchiveHidden:true,serverDataUnchanged:true};
}
