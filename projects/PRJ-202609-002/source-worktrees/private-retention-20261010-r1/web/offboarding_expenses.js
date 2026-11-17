/* Employee-ID expense navigation, always read current facts; never pays or clears salary. */
const OffboardingExpensesUI=(()=>{
  let employeeId=null;
  const amount=value=>value===null?'尚未核准':Number(value).toLocaleString('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:2})+' 元';
  async function open(id){
    const check=await api('/api/people/employment/'+encodeURIComponent(id)+'/expense-check');
    notice('');
    employeeId=id;
    const pending=check.items.filter(item=>!item.ready).length;
    const heading=pending?'还有 '+pending+' 笔报销需要处理':'已登记的关联报销核对完成';
    openDialog('核对员工报销',`<p class="note-block">${esc(heading)}</p><p class="small muted">${esc(check.notice)}</p><div class="actions"><button type="button" data-expense-refresh="${esc(id)}">重新核对</button><button type="button" data-expense-employee="${esc(id)}">返回员工详情</button></div><section class="section-gap">${check.items.map(item=>`<article class="wf-material"><h3>${esc(item.title)}</h3><p>${esc(item.code)} · ${esc(item.status_label)}</p>${summary([['申请金额',amount(item.requested)],['批准金额',amount(item.approved)],['已付净额',amount(item.net)],['待核对余额',amount(item.remaining)]])}${item.problems.map(problem=>`<p class="note-block">${esc(problem)}</p>`).join('')}<button type="button" data-expense-source="${esc(item.id)}">打开原报销单</button></article>`).join('')||'<p>没有找到已关联这位员工的报销。请核对是否有未登记或未关联的费用。</p>'}</section>`);
  }
  document.addEventListener('click',async event=>{
    const button=event.target.closest('[data-expense-check],[data-expense-refresh],[data-expense-employee],[data-expense-source]');
    if(!button)return;button.disabled=true;
    try{
      if(button.dataset.expenseCheck||button.dataset.expenseRefresh)await open(button.dataset.expenseCheck||button.dataset.expenseRefresh);
      else if(button.dataset.expenseSource){
        await ReimbursementUI.openFromReminder(button.dataset.expenseSource);
        document.querySelector('#dialog-body').insertAdjacentHTML('afterbegin',`<div class="actions"><button type="button" data-expense-refresh="${esc(employeeId)}">返回员工报销核对</button></div>`);
      }else{
        state.page='people';await refresh();showDetail('people',button.dataset.expenseEmployee);
      }
    }catch(error){notice('暂时无法打开员工报销，请刷新后重试。',true);}finally{if(button.isConnected)button.disabled=false;}
  });
  return {open};
})();
