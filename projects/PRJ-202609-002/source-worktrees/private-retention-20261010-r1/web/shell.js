'use strict';
/* Workbench shell v2: navigation tree, breadcrumbs, command palette, toasts,
   loading states and page transitions. Presentation only: every business
   action still goes through the existing page modules, APIs and permissions.
   Navigation reuses app.js's own [data-page] click handler, so page leave/
   generation guards and role checks behave exactly as before. */
window.ShellUI=(()=>{
  const q=selector=>document.querySelector(selector);
  const qa=selector=>Array.from(document.querySelectorAll(selector));
  const text=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const prefs={
    get(key,fallback){try{const raw=window.localStorage.getItem('erp.shell.'+key);return raw===null?fallback:JSON.parse(raw);}catch(_){return fallback;}},
    set(key,value){try{window.localStorage.setItem('erp.shell.'+key,JSON.stringify(value));}catch(_){}}
  };
  const paths={
    home:'<path d="M3 10.5 12 3l9 7.5"/><path d="M5 9.5V21h5v-6h4v6h5V9.5"/>',
    briefcase:'<rect x="3" y="7" width="18" height="13" rx="2"/><path d="M8 7V5a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2M3 12.5h18"/>',
    users:'<circle cx="9" cy="8" r="3.5"/><path d="M2.5 20a6.5 6.5 0 0 1 13 0"/><path d="M16 4.6a3.5 3.5 0 0 1 0 6.8M18 14a6.5 6.5 0 0 1 3.5 6"/>',
    flow:'<rect x="3" y="3" width="6" height="6" rx="1.5"/><rect x="15" y="15" width="6" height="6" rx="1.5"/><path d="M6 9v4a2 2 0 0 0 2 2h7"/><path d="M15 6h3a2 2 0 0 1 2 2v3"/>',
    chart:'<path d="M3 3v18h18"/><path d="M7 15l4-4 3 3 5-6"/>',
    receipt:'<path d="M5 3h14v18l-3-2-2 2-2-2-2 2-2-2-3 2z"/><path d="M9 8h6M9 12h6"/>',
    wallet:'<rect x="3" y="6" width="18" height="14" rx="2"/><path d="M3 10h18M16 15h2"/><path d="M6 6l9-3 1.5 3"/>',
    box:'<path d="M21 8 12 3 3 8v8l9 5 9-5z"/><path d="M3 8l9 5 9-5M12 13v8"/>',
    spark:'<path d="M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8z"/><path d="M19 15l.8 2.2L22 18l-2.2.8L19 21l-.8-2.2L16 18l2.2-.8z"/>',
    database:'<ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v14c0 1.7 3.6 3 8 3s8-1.3 8-3V5"/><path d="M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3"/>',
    bell:'<path d="M6 16V11a6 6 0 0 1 12 0v5l2 2H4z"/><path d="M10 21h4"/>',
    pulse:'<path d="M3 12h4l3-7 4 14 3-7h4"/>',
    scale:'<path d="M12 3v18M5 21h14M4 8h16"/><path d="m4 8-2 6a3 3 0 0 0 4 0zM20 8l-2 6a3 3 0 0 0 4 0z"/>',
    building:'<rect x="4" y="3" width="16" height="18" rx="1.5"/><path d="M9 7h2M13 7h2M9 11h2M13 11h2M9 15h2M13 15h2M10 21v-3h4v3"/>',
    folder:'<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
    search:'<circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/>',
    arrow:'<path d="M5 12h14M13 6l6 6-6 6"/>',
    clock:'<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    dot:'<circle cx="12" cy="12" r="3"/>',
    collapse:'<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M9 4v16M15 10l-2 2 2 2"/>',
    logout:'<path d="M15 4h3a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2h-3M10 16l-4-4 4-4M6 12h10"/>',
    plus:'<path d="M12 5v14M5 12h14"/>'
  };
  const icon=(name,size=18)=>'<svg class="shell-icon" viewBox="0 0 24 24" width="'+size+'" height="'+size+'" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">'+(paths[name]||paths.dot)+'</svg>';
  const pages={
    'office-work':{icon:'home',label:'工作台'},
    'office-business':{icon:'briefcase',label:'业务办理'},
    'office-people':{icon:'users',label:'人员与薪资'},
    'office-workflows':{icon:'flow',label:'流程中心'},
    'office-attribution':{icon:'chart',label:'报表与审计'},
    'office-receipts':{icon:'receipt',label:'票据收件箱'},
    'office-money':{icon:'wallet',label:'财务登记'},
    'office-inventory':{icon:'box',label:'库存查询'},
    'office-agents':{icon:'spark',label:'智能助手'},
    'erp':{icon:'database',label:'基础资料'},
    'office-access':{icon:'users',label:'角色与授权'},
    'office-dictionary':{icon:'folder',label:'字典管理'},
    'office-hr-archive':{icon:'users',label:'员工档案'},
    'office-hr-movements':{icon:'flow',label:'异动管理'},
    'office-hr-travel':{icon:'wallet',label:'差旅差补'},
    'office-hr-assignments':{icon:'briefcase',label:'项目派驻'},
    'office-hr-rewards':{icon:'spark',label:'奖惩管理'},
    'office-hr-violations':{icon:'scale',label:'违纪单'},
    'office-hr-certificates':{icon:'bell',label:'证件与提醒'},
    'office-hr-policies':{icon:'scale',label:'制度库'},
    'office-hr-templates':{icon:'folder',label:'文书模板'},
    'office':{icon:'folder',label:'业务办理（旧）'},
    overview:{icon:'home',label:'工作总览'},
    workflows:{icon:'flow',label:'流程办理'},
    reminders:{icon:'bell',label:'提醒与跟进'},
    monitoring:{icon:'pulse',label:'运行监控'},
    agents:{icon:'spark',label:'智能体中心'},
    finance:{icon:'wallet',label:'财务票据'},
    legal:{icon:'scale',label:'合同法务'},
    people:{icon:'users',label:'人力事项'},
    admin:{icon:'building',label:'行政事务'},
    stock:{icon:'box',label:'耗材库存'},
    cashbook:{icon:'wallet',label:'收付款记录'},bank:{icon:'wallet',label:'银行流水'},obligations:{icon:'wallet',label:'应收应付'},
    reimbursements:{icon:'receipt',label:'费用报销'},planning:{icon:'chart',label:'资金计划'}
  };
  const parentPage={cashbook:'finance',bank:'finance',obligations:'finance',reimbursements:'finance',planning:'finance',stock:'admin'};
  const roleNames={ADMIN:'管理员',OPERATOR:'财务登记',REVIEWER:'审批人',BUSINESS_USER:'业务经办'};
  const groupIcons={procurement:'briefcase',inventory:'box',finance:'wallet',sales:'chart',payroll:'users',setup:'database',employee:'users',['people-admin']:'folder'};
  let lastPage='',syncQueued=false,baseTitle='',subSignature='',toastTimer=0,paletteItems=[],paletteIndex=0,paletteReturn=null;

  const st=()=>typeof state==='undefined'?null:state;
  const platform=()=>st()?.identity?.identity_mode==='platform';
  const visible=element=>!!element&&!element.hidden&&!element.closest('[hidden]');
  const business=()=>window.OfficeBusinessUI&&typeof OfficeBusinessUI.catalog==='function'?OfficeBusinessUI:null;
  const peopleUI=()=>window.OfficePeopleUI&&typeof OfficePeopleUI.catalog==='function'?OfficePeopleUI:null;

  /* Navigation: reuse app.js's own [data-page] handler so leave()/generation
     guards and refresh rules stay identical to a sidebar click. */
  function go(page,attrs={}){
    const button=document.createElement('button');
    button.type='button';button.hidden=true;button.dataset.page=page;
    Object.entries(attrs).forEach(([key,value])=>{button.dataset[key]=value;});
    document.body.appendChild(button);
    try{button.click();}finally{button.remove();}
  }
  function applySelection(source){
    const data=source.dataset||{};
    if(data.shellBiz||data.shellBizGroup){business()?.select({tab:data.shellBiz||'',group:data.shellBizGroup||''});return true;}
    if(data.shellPeople||data.shellPeopleGroup){peopleUI()?.select({tab:data.shellPeople||'',group:data.shellPeopleGroup||''});return true;}
    return false;
  }
  document.addEventListener('click',event=>{
    const source=event.target.closest?.('[data-shell-biz],[data-shell-biz-group],[data-shell-people],[data-shell-people-group]');
    if(source&&source.dataset.page)applySelection(source);
  },true);

  function decorateNav(){
    qa('#office-navigation button.nav[data-page]').forEach(button=>{
      if(button.querySelector('.shell-icon')||button.classList.contains('shell-sub'))return;
      const meta=pages[button.dataset.page];
      button.insertAdjacentHTML('afterbegin',icon(meta?.icon||'dot'));
      const label=(button.getAttribute('aria-label')||button.querySelector('span:not([aria-hidden])')?.textContent||button.textContent||'').trim();
      if(label&&!button.title)button.title=label.split(/\s+/)[0];
    });
    const collapse=q('#shell-collapse');
    if(collapse&&!collapse.querySelector('.shell-icon'))collapse.insertAdjacentHTML('afterbegin',icon('collapse'));
    const search=q('#shell-search');
    if(search&&!search.querySelector('.shell-icon'))search.insertAdjacentHTML('afterbegin',icon('search',16));
  }
  function buildSubnav(){
    const biz=business(),ppl=peopleUI();
    const bizGroups=platform()&&biz?biz.catalog():[];
    const pplGroups=platform()&&ppl?ppl.catalog():[];
    const signature=JSON.stringify([bizGroups.map(x=>[x.id,x.keys.length]),pplGroups.map(x=>[x.id,x.keys.length])]);
    if(signature===subSignature)return;
    subSignature=signature;
    const render=(groups,page,attr)=>groups.map(group=>'<button type="button" class="nav shell-sub" data-page="'+page+'" data-'+attr+'="'+text(group.id)+'" title="'+text(group.hint||group.label)+'"><span>'+text(group.label)+'</span><small>'+group.keys.length+'</small></button>').join('');
    const bizHost=q('#shell-sub-business'),pplHost=q('#shell-sub-people');
    if(bizHost)bizHost.innerHTML=render(bizGroups,'office-business','shell-biz-group');
    if(pplHost)pplHost.innerHTML=render(pplGroups,'office-people','shell-people-group');
  }
  function navKickers(){
    qa('#office-navigation .ia-nav-kicker').forEach(kicker=>{
      const block=kicker.parentElement;
      kicker.hidden=!qa('#office-navigation .ia-nav-kicker').length||!Array.from(block.querySelectorAll('button.nav[data-page]')).some(visible);
    });
    qa('.shell-nav-group').forEach(group=>{const main=group.querySelector(':scope > button.nav');group.hidden=!!main&&main.hidden;});
  }

  function currentWhere(){
    const s=st();if(!s)return null;
    const page=s.page,meta=pages[page]||{label:(typeof labels!=='undefined'&&labels[page])||page};
    const result={page,label:meta.label,icon:meta.icon,group:'',groupLabel:'',tab:'',tabLabel:''};
    const scope=page==='office-business'?business():page==='office-people'?peopleUI():null;
    if(scope&&typeof scope.active==='function'){
      const pressedGroup=q('#content .business-domain-tabs [aria-pressed="true"],#content .people-domain-tabs [aria-pressed="true"]');
      const active=scope.active();
      result.group=pressedGroup?.dataset.group||active.group;
      result.groupLabel=pressedGroup?.querySelector('strong')?.textContent||active.groupLabel;
      result.tab=active.tab;result.tabLabel=active.label;
    }
    if(parentPage[page]){result.parent=parentPage[page];result.parentLabel=pages[parentPage[page]]?.label;}
    return result;
  }
  function renderBreadcrumb(where){
    const host=q('#shell-breadcrumb');if(!host||!where)return;
    const crumbs=[];
    if(where.parent)crumbs.push('<button type="button" data-page="'+text(where.parent)+'">'+text(where.parentLabel)+'</button>');
    crumbs.push(where.group?'<button type="button" data-page="'+text(where.page)+'">'+text(where.label)+'</button>':'<strong>'+text(where.label)+'</strong>');
    if(where.group){
      const attr=where.page==='office-business'?'data-shell-biz-group':'data-shell-people-group';
      crumbs.push(where.tabLabel?'<button type="button" data-page="'+text(where.page)+'" '+attr+'="'+text(where.group)+'">'+text(where.groupLabel)+'</button>':'<strong>'+text(where.groupLabel)+'</strong>');
      if(where.tabLabel)crumbs.push('<strong aria-current="page">'+text(where.tabLabel)+'</strong>');
    }
    host.innerHTML='<span class="shell-crumb-home">'+icon(where.icon||'dot',15)+'</span>'+crumbs.join('<span class="shell-crumb-sep" aria-hidden="true">/</span>');
  }
  function renderKicker(where){
    const kicker=q('#shell-kicker');if(!kicker||!where)return;
    kicker.textContent=where.group?where.label+' · '+where.groupLabel:(where.parentLabel||'');
    kicker.hidden=!kicker.textContent;
  }
  function renderRelated(where){
    const host=q('#shell-related');if(!host)return;
    const spec=platform()&&typeof iaModules!=='undefined'?iaModules[where?.page]:null;
    if(!spec||['office-business','office-people','office-work'].includes(where.page)){host.hidden=true;host.innerHTML='';return;}
    const links=spec.links.filter(([target])=>target!==where.page).map(([target,label,meta])=>{
      let attrs='data-page="'+text(target)+'"';
      if(target.startsWith('biz:'))attrs='data-page="office-business" data-shell-biz="'+text(target.slice(4))+'"';
      if(target.startsWith('people:'))attrs='data-page="office-people" data-shell-people="'+text(target.slice(7))+'"';
      const page=target.startsWith('biz:')?'office-business':target.startsWith('people:')?'office-people':target;
      const allowed=qa('#office-navigation button.nav[data-page="'+page+'"]').some(visible);
      return allowed?'<button type="button" class="shell-chip" '+attrs+' title="'+text(meta)+'">'+text(label)+icon('arrow',13)+'</button>':'';
    }).join('');
    host.innerHTML=links?'<span>相关入口</span>'+links:'';host.hidden=!links;
  }
  function markNav(where){
    if(!where)return;
    const current=where.parent||where.page;
    qa('#office-navigation button.nav[data-page]').forEach(button=>{
      const sub=button.classList.contains('shell-sub');
      const groupKey=button.dataset.shellBizGroup||button.dataset.shellPeopleGroup||'';
      const on=sub?button.dataset.page===current&&groupKey===where.group:button.dataset.page===current;
      if(on)button.setAttribute('aria-current','page');else button.removeAttribute('aria-current');
    });
    const opened=prefs.get('openGroups',['office-business']);
    qa('.shell-nav-group').forEach(group=>{
      const open=group.dataset.shellGroup===current||opened.includes(group.dataset.shellGroup);
      group.classList.toggle('is-open',open);
      const caret=group.querySelector('.shell-caret');
      if(caret){caret.setAttribute('aria-expanded',String(open));caret.disabled=group.dataset.shellGroup===current;}
    });
  }
  document.addEventListener('click',event=>{
    const caret=event.target.closest?.('.shell-caret[data-shell-toggle]');if(!caret)return;
    event.preventDefault();
    const key=caret.dataset.shellToggle,opened=new Set(prefs.get('openGroups',['office-business']));
    if(opened.has(key))opened.delete(key);else opened.add(key);
    prefs.set('openGroups',[...opened]);queue();
  });
  function remember(where){
    if(!where||!platform())return;
    const entry=where.tab?{page:where.page,tab:where.tab,label:where.tabLabel,hint:where.label+' · '+where.groupLabel}:{page:where.page,label:where.label,hint:''};
    const list=prefs.get('recent',[]).filter(x=>!(x.page===entry.page&&(x.tab||'')===(entry.tab||'')));
    list.unshift(entry);prefs.set('recent',list.slice(0,6));
  }
  function loadingMarks(){
    qa('#content > p:only-child, #business-body > p:only-child, #content > section > p:only-child').forEach(p=>{
      p.classList.toggle('shell-loading',/^正在/.test((p.textContent||'').trim()));
    });
  }
  function sync(){
    syncQueued=false;
    const s=st();if(!s)return;
    if(!baseTitle)baseTitle=document.title||'职能工作台';
    document.body.classList.toggle('shell-platform',platform());
    decorateNav();buildSubnav();navKickers();
    const where=currentWhere();
    markNav(where);renderBreadcrumb(where);renderKicker(where);renderRelated(where);loadingMarks();
    const head=where?.tabLabel||where?.label;
    if(head)document.title=head+' · '+baseTitle.replace(/^.*?(职能工作台)/,'$1');
    const signature=where?where.page+'|'+(where.tab||''):'';
    if(signature&&signature!==lastPage){
      const pageChanged=lastPage.split('|')[0]!==where.page;
      lastPage=signature;remember(where);
      if(pageChanged){const content=q('#content');if(content){content.classList.remove('shell-enter');void content.offsetWidth;content.classList.add('shell-enter');}window.scrollTo?.({top:0});}
    }
  }
  function queue(){if(syncQueued)return;syncQueued=true;(window.requestAnimationFrame||setTimeout)(sync);}

  function wrapRender(){
    if(typeof window.render!=='function'||window.render.__shell)return;
    const original=window.render;
    const wrapped=function(){const result=original.apply(this,arguments);queue();return result;};
    wrapped.__shell=true;window.render=wrapped;
  }

  /* Toasts: #notice keeps its text and class exactly as app.js writes them;
     the shell only animates and dismisses it visually. */
  function watchNotice(){
    const notice=q('#notice');if(!notice)return;
    const show=()=>{
      clearTimeout(toastTimer);
      const has=!!notice.textContent.trim();
      if(notice.classList.contains('shell-toast-visible')!==has)notice.classList.toggle('shell-toast-visible',has);
      if(notice.classList.contains('shell-toast-dismissed'))notice.classList.remove('shell-toast-dismissed');
      if(has&&!notice.classList.contains('error'))toastTimer=setTimeout(()=>notice.classList.add('shell-toast-dismissed'),5200);
    };
    // Text changes only: classList writes always emit attribute records, so observing
    // class here would re-trigger show() forever. app.js sets className in the same task.
    new MutationObserver(show).observe(notice,{childList:true,characterData:true,subtree:true});
    notice.addEventListener('click',()=>{clearTimeout(toastTimer);notice.classList.add('shell-toast-dismissed');});
  }

  function setupUser(){
    const account=q('#shell-user .account'),avatar=q('#shell-avatar'),roles=q('#shell-user-roles'),menu=q('#shell-user');
    const paint=()=>{
      const name=(account?.textContent||'').trim();
      if(avatar)avatar.textContent=(name.replace(/[（(].*$/,'').replace(/^测试/,'').trim()[0]||'用').toUpperCase();
      const list=st()?.identity?.roles||[];
      if(roles)roles.textContent=list.length?list.map(x=>roleNames[x]||x).join(' · '):'本地账户';
    };
    if(account)new MutationObserver(paint).observe(account,{childList:true,characterData:true,subtree:true});
    paint();
    document.addEventListener('click',event=>{if(menu?.open&&!menu.contains(event.target))menu.open=false;});
    menu?.addEventListener('click',event=>{if(event.target.closest('.shell-user-menu button'))menu.open=false;});
  }

  function setupCollapse(){
    const button=q('#shell-collapse');
    const apply=collapsed=>{document.body.classList.toggle('shell-collapsed',collapsed);button?.setAttribute('aria-pressed',String(collapsed));const label=button?.querySelector('span');if(label)label.textContent=collapsed?'展开侧栏':'收起侧栏';if(button)button.title=(collapsed?'展开侧栏':'收起侧栏')+'（[）';};
    apply(!!prefs.get('collapsed',false));
    button?.addEventListener('click',()=>{const next=!document.body.classList.contains('shell-collapsed');prefs.set('collapsed',next);apply(next);});
    q('#shell-scrim')?.addEventListener('click',()=>{const toggle=q('#office-menu-toggle');if(toggle?.getAttribute('aria-expanded')==='true')toggle.click();});
    return apply;
  }

  /* Command palette */
  function paletteSource(){
    const items=[],seen=new Set();
    const add=item=>{const key=item.key;if(seen.has(key))return;seen.add(key);items.push(item);};
    const recent=platform()?prefs.get('recent',[]):[];
    const navButtons=qa('#office-navigation button.nav[data-page]').filter(button=>visible(button)&&!button.classList.contains('shell-sub'));
    const allowedPages=new Set(navButtons.map(button=>button.dataset.page));
    recent.forEach(entry=>{if(!allowedPages.has(entry.page))return;add({key:'recent:'+entry.page+':'+(entry.tab||''),section:'最近访问',label:entry.label,hint:entry.hint||'页面',icon:'clock',run:()=>entry.tab?openTab(entry.page,entry.tab):go(entry.page)});});
    navButtons.forEach(button=>{
      const page=button.dataset.page,meta=pages[page]||{};
      const label=(button.getAttribute('aria-label')||button.querySelector('span:not([aria-hidden])')?.textContent||button.textContent||'').trim().split(/\s+/)[0];
      add({key:'page:'+page,section:'页面',label:label||meta.label,hint:button.querySelector('small')?.textContent||'',icon:meta.icon,run:()=>go(page)});
    });
    if(platform()&&allowedPages.has('office-business'))(business()?.catalog()||[]).forEach(group=>group.keys.forEach(item=>add({key:'biz:'+item.key,section:'业务办理',label:item.label,hint:group.label,icon:groupIcons[group.id]||'briefcase',run:()=>openTab('office-business',item.key)})));
    if(platform()&&allowedPages.has('office-people'))(peopleUI()?.catalog()||[]).forEach(group=>group.keys.forEach(item=>add({key:'people:'+item.key,section:'人员与薪资',label:item.label,hint:group.label,icon:groupIcons[group.id]||'users',run:()=>openTab('office-people',item.key)})));
    if(platform()&&allowedPages.has('office-work'))add({key:'action:work-create',section:'快捷操作',label:'新建工作项',hint:'工作台',icon:'plus',run:()=>{go('office-work');waitFor('[data-ow="create"]',button=>button.click());}});
    add({key:'action:collapse',section:'快捷操作',label:document.body.classList.contains('shell-collapsed')?'展开侧栏':'收起侧栏',hint:'快捷键 [',icon:'collapse',run:()=>q('#shell-collapse')?.click()});
    if(q('#logout'))add({key:'action:logout',section:'快捷操作',label:'退出登录',hint:'结束当前会话',icon:'logout',run:()=>q('#logout')?.click()});
    return items;
  }
  function openTab(page,tab){go(page,page==='office-business'?{shellBiz:tab}:{shellPeople:tab});}
  function waitFor(selector,callback,tries=40){const found=q(selector);if(found){callback(found);return;}if(tries>0)setTimeout(()=>waitFor(selector,callback,tries-1),100);}
  function score(item,needle){
    if(!needle)return item.section==='最近访问'?3:item.section==='页面'?2:1;
    const label=item.label.toLowerCase(),hint=(item.hint||'').toLowerCase()+' '+item.section.toLowerCase();
    if(label===needle)return 100;if(label.startsWith(needle))return 80;if(label.includes(needle))return 60;
    if(hint.includes(needle))return 30;
    let at=0;for(const ch of needle){at=label.indexOf(ch,at);if(at<0)return 0;at++;}
    return 10;
  }
  function paintPalette(){
    const input=q('#shell-palette-q'),list=q('#shell-palette-list');if(!input||!list)return;
    const needle=input.value.trim().toLowerCase();
    const source=paletteSource();
    let ranked=source.map(item=>({item,s:score(item,needle)-(needle?item.label.length*.01:0)})).filter(x=>x.s>0);
    if(needle)ranked.sort((a,b)=>b.s-a.s);
    else ranked=ranked.filter(x=>x.item.section!=='业务办理'&&x.item.section!=='人员与薪资'||ranked.length<20);
    paletteItems=ranked.slice(0,needle?40:24).map(x=>x.item);
    if(paletteIndex>=paletteItems.length)paletteIndex=0;
    let section='';
    list.innerHTML=paletteItems.map((item,index)=>{
      const head=item.section!==section?'<li class="shell-palette-section" role="presentation">'+text(section=item.section)+'</li>':'';
      return head+'<li role="option" id="shell-opt-'+index+'" class="shell-palette-item" data-index="'+index+'" aria-selected="'+(index===paletteIndex)+'">'+icon(item.icon||'dot',16)+'<span class="shell-palette-label">'+text(item.label)+'</span><span class="shell-palette-hint">'+text(item.hint||'')+'</span>'+icon('arrow',14)+'</li>';
    }).join('')||'<li class="shell-palette-empty" role="presentation">没有匹配的功能，换个关键词试试，例如“付款”“工资”“库存”。</li>';
    input.setAttribute('aria-activedescendant',paletteItems.length?'shell-opt-'+paletteIndex:'');
    list.querySelector('[aria-selected="true"]')?.scrollIntoView?.({block:'nearest'});
  }
  function buildPalette(){
    if(q('#shell-palette'))return;
    document.body.insertAdjacentHTML('beforeend','<div class="shell-palette" id="shell-palette" hidden><div class="shell-palette-backdrop" data-shell-close></div><div class="shell-palette-panel" role="dialog" aria-modal="true" aria-label="快速跳转"><div class="shell-palette-input">'+icon('search',18)+'<input id="shell-palette-q" type="text" autocomplete="off" spellcheck="false" placeholder="输入功能、单据类型或页面，例如：付款、工资、采购订单" role="combobox" aria-expanded="true" aria-controls="shell-palette-list" aria-autocomplete="list"><kbd>Esc</kbd></div><ul id="shell-palette-list" class="shell-palette-list" role="listbox" aria-label="搜索结果"></ul><div class="shell-palette-foot"><span><kbd>↑</kbd><kbd>↓</kbd>选择</span><span><kbd>Enter</kbd>打开</span><span><kbd>Esc</kbd>关闭</span></div></div></div>');
    const root=q('#shell-palette'),input=q('#shell-palette-q'),list=q('#shell-palette-list');
    input.addEventListener('input',()=>{paletteIndex=0;paintPalette();});
    input.addEventListener('keydown',event=>{
      if(event.key==='ArrowDown'||event.key==='ArrowUp'){event.preventDefault();const n=paletteItems.length;if(!n)return;paletteIndex=(paletteIndex+(event.key==='ArrowDown'?1:-1)+n)%n;paintPalette();}
      else if(event.key==='Enter'){event.preventDefault();runPalette(paletteIndex);}
      else if(event.key==='Escape'){event.preventDefault();closePalette();}
      else if(event.key==='Tab'){event.preventDefault();}
    });
    list.addEventListener('mousemove',event=>{const option=event.target.closest('[data-index]');if(option&&Number(option.dataset.index)!==paletteIndex){paletteIndex=Number(option.dataset.index);qa('#shell-palette-list [aria-selected="true"]').forEach(x=>x.setAttribute('aria-selected','false'));option.setAttribute('aria-selected','true');}});
    list.addEventListener('click',event=>{const option=event.target.closest('[data-index]');if(option)runPalette(Number(option.dataset.index));});
    root.addEventListener('click',event=>{if(event.target.closest('[data-shell-close]'))closePalette();});
  }
  function openPalette(){
    if(q('#workspace')?.hidden||q('#detail')?.open)return;
    buildPalette();
    const root=q('#shell-palette'),input=q('#shell-palette-q');
    paletteReturn=document.activeElement;paletteIndex=0;input.value='';
    root.hidden=false;document.body.classList.add('shell-palette-open');
    paintPalette();input.focus();
  }
  function closePalette(){
    const root=q('#shell-palette');if(!root||root.hidden)return;
    root.hidden=true;document.body.classList.remove('shell-palette-open');
    if(paletteReturn&&document.contains(paletteReturn))paletteReturn.focus?.();
  }
  function runPalette(index){const item=paletteItems[index];if(!item)return;closePalette();item.run();}

  function typing(target){return !!target&&(target.isContentEditable||/^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName));}
  function setupKeys(){
    document.addEventListener('keydown',event=>{
      if((event.ctrlKey||event.metaKey)&&!event.altKey&&(event.key==='k'||event.key==='K')){event.preventDefault();const root=q('#shell-palette');if(root&&!root.hidden)closePalette();else openPalette();return;}
      if(event.ctrlKey||event.metaKey||event.altKey||typing(event.target)||q('#detail')?.open)return;
      if(event.key==='/'&&!q('#workspace')?.hidden){event.preventDefault();openPalette();}
      else if(event.key==='['&&!q('#workspace')?.hidden){q('#shell-collapse')?.click();}
      else if(event.key==='Escape'){const menu=q('#shell-user');if(menu?.open)menu.open=false;}
    });
    q('#shell-search')?.addEventListener('click',openPalette);
  }

  function setupObservers(){
    const content=q('#content');
    if(content)new MutationObserver(queue).observe(content,{childList:true,subtree:true});
    const workspace=q('#workspace');
    if(workspace)new MutationObserver(queue).observe(workspace,{attributes:true,attributeFilter:['hidden']});
    const title=q('#page-title');
    if(title)new MutationObserver(queue).observe(title,{childList:true,characterData:true,subtree:true});
    content?.addEventListener('animationend',event=>{if(event.target===content)content.classList.remove('shell-enter');});
  }

  function start(){
    wrapRender();decorateNav();watchNotice();setupUser();setupCollapse();setupKeys();setupObservers();queue();
    // app.js may have rendered before this file evaluated; one more pass once identity is known.
    setTimeout(()=>{wrapRender();queue();},400);
  }
  if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',start);else start();
  return {open:openPalette,close:closePalette,sync:queue,go};
})();
