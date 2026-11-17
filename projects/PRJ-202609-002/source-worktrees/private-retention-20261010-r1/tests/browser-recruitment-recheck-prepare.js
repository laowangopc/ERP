async (page) => {
  if (page.url() !== 'http://127.0.0.1:18877/') throw new Error('Owned synthetic fixture only');
  const result = await page.evaluate(async () => {
    if (realData) throw new Error('Production setup refused');
    const root = '/api/people/recruitment';
    const post = async (path, body) => {
      const response = await fetch(path, {method:'POST', headers:{'Content-Type':'application/json',
        'X-CSRF-Token':state.csrf}, body:JSON.stringify(body)});
      if (!response.ok) throw new Error('Synthetic setup failed: '+response.status);
      return response.json();
    };
    let row = await post(root, {key:crypto.randomUUID(),code:'TEST-C-RECHECK-H11',
      name:'测试候选人重新核对',role:'测试行政岗位',applied_on:'2026-10-07',
      review_due:'2026-10-07',source_reference:'TEST-RECHECK-SETUP',
      evidence_mode:'originals_required',synthetic:true});
    const command = extra => ({key:crypto.randomUUID(),version:row.version,...extra});
    const upload = async purpose => {
      const response = await fetch(root+'/'+row.id+'/originals',{method:'POST',headers:{
        'Content-Type':'application/octet-stream','X-CSRF-Token':state.csrf,
        'X-Command-Key':crypto.randomUUID(),'X-Record-Version':String(row.version),
        'X-File-Name':encodeURIComponent('TEST-'+purpose+'.txt'),
        'X-Change-Reason':encodeURIComponent('虚构网页异常验证依据'),
        'X-Evidence-Purpose':purpose,'X-Confirm-Ordinary-Evidence':'true'},
        body:'Fictional '+purpose+' evidence for isolated browser QA'});
      if(!response.ok) throw new Error('Synthetic upload failed: '+response.status);
      row=await response.json();return row.data.originals.at(-1);
    };
    row=await post(root+'/'+row.id+'/interview',command({interview_on:'2026-10-07',note:'虚构面试安排'}));
    const interview=await upload('interview_result');
    row=await post(root+'/'+row.id+'/interview-result',command({result:'passed',decided_on:'2026-10-07',
      offer_due:'2026-10-07',note:'虚构面试通过',evidence_ids:[interview]}));
    const approval=await upload('offer_approval'),response=await upload('offer_response');
    row=await post(root+'/'+row.id+'/offer-result',command({result:'accepted',decided_on:'2026-10-07',
      handoff_due:'2026-10-07',approval_reference:'TEST-RECHECK-APPROVAL',
      acceptance_reference:'TEST-RECHECK-RESPONSE',note:'虚构录用依据已登记',
      approval_evidence_ids:[approval],acceptance_evidence_ids:[response]}));
    return {id:row.id,code:row.data.code,status:row.data.status,version:row.version,
      originals:row.data.originals,setup_via:'normal authenticated local API',model_requests:0};
  });
  console.log(JSON.stringify(result));
}
