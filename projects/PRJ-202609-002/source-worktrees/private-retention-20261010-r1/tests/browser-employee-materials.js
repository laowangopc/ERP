// CLI-driven visible forms on a dedicated synthetic loopback fixture only.
async (page) => {
  if(page.url()!=='http://127.0.0.1:18875/')throw new Error('Dedicated synthetic fixture required');
  const errors=[],b=name=>page.getByRole('button',{name,exact:true}),f=name=>page.getByLabel(name,{exact:true});
  const out='D:/CodexRuntime/function-agents-integration/employee-materials-browser-profile-20261007/output/playwright/';
  page.on('pageerror',e=>errors.push(e.message));
  await page.setViewportSize({width:1366,height:950});
  await b('登记材料清单').click();
  await f('清单批准依据').fill('虚构材料目录批准 CATALOG-01');
  await f('本次清单说明').fill('虚构普通工作资料核对清单，不含敏感资料');
  await f('我已核对以上内容，确认记录本次操作。').check();
  await b('确认保存材料清单').click();
  await page.getByText('请说明各办理阶段为何不另行补收材料，并填写批准依据。',{exact:true}).last().waitFor();
  if(!await page.locator('#mat-catalog').isVisible())throw new Error('Empty catalog error lost form');
  await b('增加材料条目').click();await f('材料名称').fill('核准的办公安排');
  await f('适用岗位（可空）').fill('测试运营');
  await page.screenshot({path:out+'catalog-form-desktop.png'});
  await page.setViewportSize({width:390,height:844});
  if(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth||document.querySelector('dialog').scrollWidth>document.querySelector('dialog').clientWidth+1))throw new Error('Narrow catalog overflow');
  await page.locator('#dialog-body').evaluate(el=>el.scrollTop=0);
  await page.screenshot({path:out+'catalog-form-mobile.png'});
  await b('确认保存材料清单').click();await page.getByText('待补交 · 必收材料',{exact:true}).waitFor();
  await b('安排补收').click();await f('补收负责人').fill('虚构材料经办人');
  await f('约定补收日期').fill('2026-10-07');await f('办理说明或原因').fill('约定今天补交已核准办公安排');
  await f('我已核对以上内容，确认记录本次操作。').check();await b('核对并保存材料记录').click();
  await page.getByText('补收负责人：虚构材料经办人',{exact:false}).waitFor();
  async function upload(name,content){
    await b('上传材料原件').click();
    await f('选择材料原件').setInputFiles({name,mimeType:'text/plain',buffer:Buffer.from(content)});
    await f('上传说明').fill('上传本机虚构办公资料供核对');await b('保存材料原件').click();
    await page.getByRole('button',{name:'补交或更换后核对',exact:true}).waitFor();
  }
  async function accept(name){
    await b('补交或更换后核对').click();await f('本次核对原件').selectOption({label:name});
    await f('办理说明或原因').fill('已经对照清单核对完整，保留此前原件');
    await f('我已核对以上内容，确认记录本次操作。').check();await b('核对并保存材料记录').click();
    await page.getByText('原件已核对 · 必收材料',{exact:true}).waitFor();
  }
  await upload('虚构办公安排原件.txt','Fictional initial ordinary material');await accept('虚构办公安排原件.txt');
  await upload('虚构办公安排修订.txt','Fictional replaced ordinary material');await accept('虚构办公安排修订.txt');
  await page.getByText('本阶段材料已核对。',{exact:true}).waitFor();
  await page.getByText('补交与核对历史（3）',{exact:true}).click();
  if(await page.getByRole('link',{name:'下载此前核对原件',exact:true}).count()!==1)throw new Error('Replacement history lost original');
  const text=await page.locator('#dialog-body').innerText();
  if(/integrity_sha256|content_base64|facts_changed|material_catalog|版本号|幂等|undefined/.test(text))throw new Error('Internal terms leaked');
  await page.screenshot({path:out+'catalog-history-mobile.png'});
  await page.setViewportSize({width:1366,height:950});await page.screenshot({path:out+'catalog-history-desktop.png'});
  await b('重新核对').click();await f('办理说明或原因').fill('发现材料需再次核对，重新安排补收');
  await f('我已核对以上内容，确认记录本次操作。').check();await b('核对并保存材料记录').click();
  await page.getByText('待补交 · 必收材料',{exact:true}).waitFor();
  await page.screenshot({path:out+'catalog-reopened-desktop.png'});
  await b('关闭详情').click();await b('提醒与跟进').click();await f('提醒所属职能').selectOption('people');await b('检查更新').click();
  await page.getByText('补收员工材料 · 核准的办公安排',{exact:false}).waitFor();
  await page.screenshot({path:out+'catalog-reminder-desktop.png'});
  if(errors.length)throw new Error(JSON.stringify(errors));
  return {state:'PASS',page_errors:errors.length,checks:['empty-catalog-error-retains-form','catalog-create','desktop-mobile-no-overflow','followup','upload-and-accept','replacement-preserves-original','reopen','native-reminder'],no_direct_api_mutation_bypass:true};
}
