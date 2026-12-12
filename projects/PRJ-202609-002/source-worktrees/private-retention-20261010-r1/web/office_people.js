'use strict';
// 人员与薪资 host. The page itself (account check, profile, groups, tabs and every tab) is the React
// page `office-people` (frontend/src/pages/PeopleWorkspace.tsx). This module keeps what the classic
// shell and other pages call: the current tab for the sidebar and breadcrumb, deep links from other
// pages, the 核对私密资料 entry and the return from the fresh sign-in.
window.OfficePeopleUI=(()=>{
  const labelsMap={time:'请假、加班与考勤更正',leave:'假额与请假归属',roster:'排班计划',attendance:'打卡与日考勤',performance:'绩效与发展',compensation:'薪资方案与测算',salary_slips:'工资条与本人核对',payroll_receipts:'实际发生与累计来源',employee_advances:'借款与备用金申请',private:'私密资料',recruitment:'招聘与录用',employees:'员工与账号关联',accounts:'职能岗位与操作记录'};
  const peopleGroups=[
      {id:'employee',label:'员工事项',hint:'员工生命周期、假勤和绩效',keys:['time','leave','roster','attendance','performance']},
      {id:'payroll',label:'薪资与福利',hint:'薪资核对、工资条和员工借款',keys:['compensation','salary_slips','payroll_receipts','employee_advances']},
      {id:'people-admin',label:'人事管理',hint:'档案、招聘、账号和私密资料',keys:['recruitment','employees','accounts','private']}
  ];
  const preferred={employee:'time',payroll:'compensation','people-admin':'employees'};
  let tab='time',profile=null,pending=null,generation=0;
  const staff=()=>profile?.operator||profile?.reviewer||profile?.admin;
  const fail=error=>notice(error.message,true);
  // The React bundle is a module script and can finish after a boot-time resume (return from the fresh sign-in).
  const reactReady=()=>window.ErpReact?Promise.resolve():new Promise(done=>{document.addEventListener('erp-react:ready',done,{once:true});setTimeout(done,5000);});
  // Links that leave this page for the business pages.
  const links={
    openPayroll:id=>OfficeBusinessUI.openPayroll(id).catch(fail),
    openFunding:request=>OfficeBusinessUI.openEmployeeAdvanceFunding(request).catch(fail),
    openReturn:options=>OfficeBusinessUI.openEmployeeAdvanceReturn(options).catch(fail),
    openSource:(kind,fundingId)=>OfficeBusinessUI.openEmployeeAdvanceSource(kind,{fundingId}).catch(fail),
    openDocument:id=>OfficeBusinessUI.openDocument(id).catch(fail)
  };
  async function render(){
    const mine=++generation;
    heading('人员与薪资','围绕员工生命周期办理；薪资入账和社保缴费回到业务财务域。','');
    $('#page-actions').innerHTML='';
    await reactReady();
    if(mine!==generation||state.page!=='office-people')return;
    if(!window.ErpReact?.has('office-people')){$('#content').innerHTML='<p>页面资源未能加载，请刷新后重试。</p>';return;}
    const open=pending;pending=null;
    window.ErpReact.mount('office-people',$('#content'),{tab,open:open||undefined,links,
      onTab:next=>{if(mine===generation)tab=next;},
      onProfile:p=>{if(mine!==generation)return;profile=p;state.identity.roles=p.roles;applyOfficeNavigation();}});
  }
  function leave(){generation++;pending=null;window.ErpReact?.unmount('office-people');}
  // Open a tab (and optionally a record there) from another page or another part of the shell.
  async function go(next,value){
    if(state.page==='office-business'&&window.OfficeBusinessUI)OfficeBusinessUI.leave();
    state.page='office-people';state.renderedPage='office-people';state.navigationGeneration++;
    document.querySelectorAll('[data-page]').forEach(b=>b.classList.toggle('active',b.dataset.page==='office-people'));
    tab=next;pending=value===undefined||value===null||value===''?null:{tab:next,value};
    await render();
  }
  const openTime=id=>go('time',id),openAttendance=id=>go('attendance',id),openPerformance=id=>go('performance',id);
  const openRoster=(kind,id)=>go('roster',{kind,id});
  const openCompensation=(kind,id)=>go('compensation',kind?{kind,id}:null);
  const openSalarySlips=(options={})=>go('salary_slips',options.id||options.batchId?options:null);
  const openPayrollReceipts=(options={})=>go('payroll_receipts',options.id||options.batchId?options:null);
  const openEmployeeAdvance=id=>go('employee_advances',id),openEmployee=id=>go('employees',id),openRecruitment=id=>go('recruitment',id);
  async function openPrivate(domain,id,purpose='review'){await reactReady();await go('private',{domain,id,purpose});}
  // 核对私密资料 buttons on the recruitment and employee pages.
  document.addEventListener('click',event=>{
    const external=event.target.closest('[data-office-private-open]');
    if(external&&state.page==='office-people'){event.preventDefault();openPrivate(external.dataset.domain,external.dataset.id).catch(fail);return;}
    // Shortcuts in the page context panel (app.js) name a tab.
    const b=event.target.closest('[data-people-office="tab"]');if(!b||b.disabled||state.page!=='office-people')return;event.preventDefault();
    if(labelsMap[b.dataset.tab]){tab=b.dataset.tab;render().catch(fail);}
  });
  // Return from the fresh sign-in: /#office_private=…&subject=…&purpose=… (no credential in the URL).
  async function resume(){
    const p=new URLSearchParams(location.hash.slice(1)),which=p.get('office_private'),id=p.get('subject'),purpose=p.get('purpose');
    if(!['employee','candidate'].includes(which)||!(/^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i).test(id||'')||!['review','upload','export'].includes(purpose))return false;
    history.replaceState(null,'',location.pathname+location.search);
    await openPrivate(which,id,purpose);return true;
  }
  function selectView({group='',tab:next=''}={}){if(next&&labelsMap[next])tab=next;else if(group){const found=peopleGroups.find(x=>x.id===group);if(found)tab=preferred[group]||found.keys[0];}}
  function catalog(roles=state.identity?.roles||[]){const isStaff=profile?!!staff():roles.some(x=>['ADMIN','OPERATOR','REVIEWER'].includes(x));const isAdmin=profile?!!profile.admin:roles.includes('ADMIN');const hidden=new Set([...(isStaff?[]:['recruitment']),...(isAdmin?[]:['accounts'])]);return peopleGroups.map(group=>({id:group.id,label:group.label,hint:group.hint,keys:group.keys.filter(key=>!hidden.has(key)).map(key=>({key,label:labelsMap[key]}))})).filter(group=>group.keys.length);}
  function activeView(){const found=peopleGroups.find(group=>group.keys.includes(tab));return {tab,label:labelsMap[tab]||'',group:found?.id||'',groupLabel:found?.label||''};}
  window.addEventListener('pagehide',leave);
  return {select:selectView,catalog,active:activeView,render,leave,resume,open:openTime,openPrivate,openRoster,openAttendance,openTime,openPerformance,openCompensation,openSalarySlips,openPayrollReceipts,openEmployeeAdvance,openEmployee,openRecruitment};
})();
