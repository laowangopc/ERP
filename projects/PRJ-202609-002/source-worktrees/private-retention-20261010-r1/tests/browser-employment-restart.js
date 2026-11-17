// After a real stop/start of the dedicated synthetic instance and visible re-login.
async (page) => {
  if(page.url()!=='http://127.0.0.1:8874/')throw new Error('Dedicated instance required');
  const b=name=>page.getByRole('button',{name,exact:true}),f=name=>page.getByLabel(name,{exact:true});
  await page.setViewportSize({width:1366,height:950});await page.reload();
  // Read-only API snapshot; all record changes remain exercised through the UI.
  const rows=await page.evaluate(async()=>{const r=await fetch('/api/people/records');if(!r.ok)throw new Error('Login required');return r.json();});
  const row=rows.filter(r=>r.data.code.startsWith('TEST-EMP-')).sort((a,b)=>b.data.code.localeCompare(a.data.code))[0];
  if(!row)throw new Error('No browser journey fixture');
  if(row.data.role!=='测试研发岗位'||row.data.probation_status!=='confirmed')throw new Error('Current facts lost');
  if(row.data.employment_history.length!==4||row.data.employment_history[3].status!=='cancelled')throw new Error('History lost or cancelled plan applied');
  await b('人力事项 人').click();await page.locator('.record').filter({hasText:row.data.name}).getByRole('button',{name:'查看办理'}).click();
  await b('转正与任职记录').click();await page.locator('.wf-case-intro h3').filter({hasText:'测试研发岗位'}).waitFor();
  if(await page.locator('.wf-timeline > li').count()!==4)throw new Error('History not rendered');
  const downloadPromise=page.waitForEvent('download');await page.getByRole('link',{name:'下载核对原件'}).click();
  await (await downloadPromise).saveAs('output/playwright/employment-restart-downloaded.txt');
  await page.screenshot({path:'output/playwright/employment-restart.png'});
  await b('关闭详情').click();await b('提醒与跟进').click();await f('提醒所属职能').selectOption('people');await f('显示提醒').selectOption('closed');
  await page.locator('.rem-record').filter({hasText:row.data.name}).filter({hasText:'核对试用期结果'}).getByRole('button',{name:'查看跟进'}).click();
  await page.getByText('记录跟进：虚构评价已收齐，待登记已核准结果',{exact:false}).waitFor();
  if(await b('记录跟进').count())throw new Error('Closed reminder reopened');
  return {employeeId:row.id,version:row.version,history:row.data.employment_history.map(e=>({kind:e.kind,status:e.status})),passed:['current facts persisted','history persisted','cancelled future plan retained','original downloadable','followup persisted','closed reminder persisted']};
}
