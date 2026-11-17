// Recheck the retained fictional fixture without replaying earlier mutations.
async (page) => {
  if(page.url()!=='http://127.0.0.1:18876/')throw new Error('Dedicated fictional fixture required');
  const id='f88a510c-7435-47be-a8c9-163590cd950b';
  const get=async path=>{const r=await page.request.get('http://127.0.0.1:18876'+path);if(!r.ok())throw new Error('Read failed: '+r.status());return r.json();};
  const base='/api/people/employment/'+id,before=(await get(base)).employee;
  if(before.version!==19||!before.data.code.startsWith('TEST-'))throw new Error('Unexpected fixture; no mutation or reset');
  const contexts=Object.values(before.data.assignment_material_contexts),applied=contexts.find(c=>c.status==='applied'),pending=contexts.find(c=>c.status==='prepared');
  if(contexts.length!==2||!applied||!pending)throw new Error('Retained target history missing');
  const current=await get(base+'/materials?stage=assignment');
  const old=await get(base+'/materials?context_id='+applied.id),stale=await get(base+'/materials?context_id='+pending.id);
  if(stale.assessment.status!=='context_stale'||stale.assessment.ready||old.context.status!=='applied')throw new Error('Stale target accepted as current');
  if(current.assessment.ready||before.data.material_catalog.revision!==4)throw new Error('New current requirements bypassed');
  const accepted=Object.values(applied.entries).find(e=>e.decision==='accepted'),followup=Object.values(pending.entries).find(e=>e.followup);
  if(!accepted||accepted.history.length!==2||!followup||followup.history.length!==3)throw new Error('Independent receipt history lost');
  const original=await page.request.get('http://127.0.0.1:18876'+base+'/originals/'+accepted.original_id);
  if(!original.ok()||(await original.body()).toString()!=='Fictional approved new-job ordinary work arrangement')throw new Error('Retained original changed');
  const selector=page.getByLabel('核对哪份材料',{exact:true});
  await selector.selectOption(pending.id);await page.getByRole('heading',{name:'后续新版本岗位安排',exact:true}).waitFor();
  if(await page.getByRole('button',{name:'补交或更换后核对',exact:true}).isVisible())throw new Error('Stale target editable');
  await selector.selectOption(applied.id);await page.getByRole('heading',{name:'新岗位核准安排',exact:true}).waitFor();
  if(await page.getByRole('button',{name:'登记这次任职决定',exact:true}).count())throw new Error('Applied target reusable');
  const after=(await get(base)).employee;
  if(JSON.stringify(before)!==JSON.stringify(after))throw new Error('Read-only verification changed employee');
  return {state:'PASS',boundary:'fictional loopback; GET only; no reset/replay/provider/center',employee_id:id,employee_version:19,
    employee_before_equals_after:true,catalog_revision:4,contexts:contexts.map(c=>({id:c.id,status:c.status,role:c.after.role})),
    applied_history_count:2,pending_history_count:3,old_original_exact_bytes:true,stale_target_readonly:true,current_new_requirements_enforced:true};
}
