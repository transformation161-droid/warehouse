/* ИНСТРАКТ: единый реестр ведомостей, редактор и графики. */
'use strict';
(function statementsUI(){
 const FIELDS={sourceId:'ID строки',date:'Дата акта',site:'Объект',document:'Документ',decisionType:'Тип решения',toolType:'Тип инструмента',quantity:'Количество',cost:'Первоначальная стоимость, ₽',residual:'Остаточная стоимость, ₽',reason:'Причина списания',caseCategory:'Категория случая',investigation:'Статус расследования',decision:'Результат / решение',reimbursable:'К возмещению, ₽',reimbursed:'Фактически возмещено, ₽',responsible:'Ответственное лицо / МОЛ',comment:'Комментарий'};
 const METRICS={quantity:'Списано, ед.',cost:'Первоначальная стоимость, ₽',residual:'Остаточная стоимость, ₽',reimbursable:'К возмещению, ₽',reimbursed:'Фактически возмещено, ₽'};
 const money=k=>k!=='quantity',format=(v,k)=>v==null?'—':new Intl.NumberFormat('ru-RU',{minimumFractionDigits:k==='quantity'?0:2,maximumFractionDigits:k==='quantity'?6:4}).format(v)+(money(k)?' ₽':'');
 const value=(m,k)=>m?.[k]?.value??null;
 const allowed=()=>sessionUser&&['manager','inspector'].includes(sessionUser.role);
 const rights=()=>cached('/api/writeoff-statements/capabilities').data||{edit:false,owner:false};
 const manager=()=>rights().edit;
 const isOwner=()=>rights().owner;
 const SHORT_METRICS={quantity:'Списано, ед.',cost:'Первоначальная, ₽',residual:'Остаточная, ₽',reimbursable:'К возмещению, ₽',reimbursed:'Возмещено, ₽'};
 const btn=(text,action,extra='',primary=false)=>`<button type="button" class="btn ${primary?'primary':'secondary'}" data-wo-action="${action}" ${extra}>${esc(text)}</button>`;
 const option=(v,text,selected)=>`<option value="${attr(v??'')}"${String(v??'')===String(selected??'')?' selected':''}>${esc(text)}</option>`;
 const state={owner:'',workspaces:new Map(),cache:new Map(),pending:new Set(),errors:new Map(),busy:false,job:null,importOptions:null,other:false,overviewYear:new Date().getFullYear(),editor:null,comparisonPage:1,choices:{}};
 const identity=()=>sessionUser?sessionUser.id+':'+sessionUser.csrf:'';
 function syncOwner(){
  if(state.owner===identity())return;
  state.owner=identity();state.workspaces.clear();state.cache.clear();state.pending.clear();state.errors.clear();state.job=null;state.editor=null;state.busy=false;state.other=false;state.choices={};
 }
 function workspace(site=''){
  syncOwner();if(!state.workspaces.has(site))state.workspaces.set(site,{site,filters:{},tab:'register',page:1,selected:null,detailPage:1,matchesOnly:false,group:'sites',showValues:true,scroll:0});
  return state.workspaces.get(site);
 }
 const current=()=>workspace(ui.page==='sites'?ui.siteId||'':'');
 function params(w,detail=false){
  const q=new URLSearchParams(detail?[]:Object.entries(w.filters).filter(([,v])=>v!==''&&v!=null));
  if(w.site)q.set('site',w.site);
  q.set('page',detail?w.detailPage:w.page);q.set('limit',detail?'50':'25');
  if(detail){
   if(w.reviewOnly)q.set('reviewOnly','true');
   if(w.target?.id===w.selected){q.set('targetSite',w.target.siteId);q.set('targetDate',w.target.date||'');q.set('targetDocument',w.target.document||'')}
  }return q;
 }
 async function request(url,options={}){
  const id=identity(),actor=sessionUser;if(!actor)throw Error('Войдите в свою учётную запись');
  const r=await fetch(url,{credentials:'same-origin',cache:'no-store',...options,headers:{'X-KSU-Expected-User':actor.id,'X-CSRF-Token':actor.csrf,...options.headers}});
  let data;try{data=await r.json()}catch{data={}}
  if(id!==identity())throw Error('Учётная запись изменилась');
  if(!r.ok){const e=new Error(typeof data.detail==='string'?data.detail:data.detail?.message||'Проверьте поля и повторите действие');e.status=r.status;e.detail=data.detail;throw e}
  return data;
 }
 const post=(path,data)=>request(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});
 function cached(path){
  const key=identity()+'|'+db.revision+'|'+path,id=identity();
  if(!state.cache.has(key)&&!state.pending.has(key)&&!state.errors.has(key)){
   state.pending.add(key);
   queueMicrotask(()=>request(path).then(d=>{if(id===identity())state.cache.set(key,d)}).catch(e=>{if(id===identity())state.errors.set(key,e.message)}).finally(()=>{
    state.pending.delete(key);if(id===identity()&&!ui.modal&&['home','reports','sites'].includes(ui.page))render();
   }));
  }
  return {data:state.cache.get(key),error:state.errors.get(key)};
 }
 function dataset(w){return cached(!w.selected&&w.tab==='deleted'?'/api/writeoff-statements/deleted?site='+encodeURIComponent(w.site):w.selected?`/api/writeoff-statements/${w.selected}?${params(w,true)}`:`/api/writeoff-statements?${params(w)}`)}
 function reload(){state.cache.clear();state.errors.clear();render()}
 async function changed(){db=await request('/api/state');state.cache.clear();state.errors.clear();render()}
 function selectFilter(w,k,label,items){
  return `<div class="field"><label>${esc(label)}</label><select data-ws-filter="${k}">${option('','Все',w.filters[k])}${items.map(([v,t])=>option(v,t,w.filters[k])).join('')}</select></div>`;
 }
 function filters(w,d){
  const years=d?.reportYears||[],year=w.filters.reportYear||w.filters.reportPeriod?.slice(0,4)||d?.graphYear||new Date().getFullYear();
  return `<section class="card section-gap"><form id="ws-filters"><div class="filterbar">
  ${selectFilter(w,'reportYear','Год инвентаризации',years.map(y=>[y,y]))}
  ${selectFilter(w,'reportPeriod','Квартал инвентаризации',[1,2,3,4].map(q=>[year+'-Q'+q,q+' квартал · '+year]))}
  ${w.site?'':selectFilter(w,'site','Объект',db.sites.map(s=>[s.id,s.name]))}
  <div class="field"><label>Поиск по акту</label><input type="search" data-ws-filter="act" value="${attr(w.filters.act||'')}" placeholder="Номер или обозначение акта"></div>
  ${btn('Сбросить','clear')}</div><details><summary>Дополнительные фильтры</summary><div class="filterbar section-gap">
  ${['start','end'].map((k,i)=>`<div class="field"><label>Дата инвентаризации ${i?'по':'с'}</label><input type="date" data-ws-filter="${k}" value="${attr(w.filters[k]||'')}"></div>`).join('')}
  ${[['toolType','Тип инструмента'],['reason','Причина списания'],['responsible','МОЛ'],['investigation','Статус расследования'],['decisionType','Тип решения'],['caseCategory','Категория случая']].map(([k,l])=>selectFilter(w,k,l,(d?.facets?.[k]||[]).map(x=>[x,x]))).join('')}
  ${selectFilter(w,'metricField','Поле для отбора',Object.entries(METRICS))}${selectFilter(w,'coverage','Заполнение поля',[['all','Любое'],['known','Заполнено'],['missing','Не заполнено'],['fractional','Дробное количество']])}
  ${selectFilter(w,'recovery','Возмещение',[['review','Требует сверки'],['paid','Факт заполнен'],['missing','Факт не заполнен']])}
  <div class="field"><label>Поиск по позициям</label><input type="search" data-ws-filter="q" value="${attr(w.filters.q||'')}"></div></div></details>
  ${d?.invalidDateRows?`<p class="notice warn">${d.invalidDateRows} позиций без корректной даты акта: период не назначен, требуется сверка.</p>`:''}
  ${w.filters.inventoryYear?`<p class="notice">Год инвентаризации: ${esc(w.filters.inventoryYear)}. Отбор из «Обзора».</p>`:''}
  </form></section>`;
 }
 const metricCell=(m,k)=>`${format(value(m,k),k)}${m?.[k]&&!m[k].complete?'<small class="ws-incomplete">Неполные данные'+(m[k].unresolvedRows?' · есть несвязанные возмещения':'')+'</small>':''}`;
 function paging(page,limit,total,action='page'){
  return `<div class="actions-row section-gap ws-paging">${btn('Назад',action,`data-ws-step="-1"${page<=1?' disabled':''}`)}<span>Страница ${page} из ${Math.max(1,Math.ceil(total/limit))} · ${total} результатов</span>${btn('Далее',action,`data-ws-step="1"${page*limit>=total?' disabled':''}`)}</div>`;
 }
function registry(w,d){
 if(!d.total)return `<section class="card section-gap" id="ws-register"><h3>Реестр списаний по инвентаризациям</h3>${empty('Нет ведомостей для выбранного отбора')}</section>`;
 return `<section class="card section-gap" id="ws-register"><h3 class="card-title">Реестр списаний по инвентаризациям</h3><p class="card-subtitle">${d.statementCount} ведомостей · ${esc(d.registerScope)}</p><div class="ws-register-rows">${d.rows.map(r=>`<article class="ws-ledger-row" tabindex="0" data-ws-open="${r.id}"><div class="ws-reg-head"><div><strong>${esc(fmtDate(r.date))}</strong><small>${r.reportPeriods.map(esc).join(', ')||'—'}${r.periodMismatch?' · отличается от даты акта':''}</small></div><div>${w.site?'':`<div class="ws-reg-site">${esc(r.siteName)}</div>`}<button class="link" data-ws-open="${r.id}">${esc(r.document)}</button><small>${r.matchingRows} совпало / ${r.rowCount} позиций${r.reviewRows?` · ${r.reviewRows} требует сверки`:''}</small></div>${isOwner()?`<details class="ws-menu" data-ws-no-open><summary>Действия</summary><div>${btn('Удалить ведомость','remove-statement',`data-ws-statement="${r.id}"`)}</div></details>`:''}</div><div class="ws-register-totals">${Object.entries(SHORT_METRICS).map(([k,l])=>`<div data-ws-total="${k}"><small>${esc(l)}</small><strong>${metricCell(r.metrics,k)}</strong></div>`).join('')}</div></article>`).join('')}</div>${paging(d.page,d.limit,d.total)}</section>`;
}
function graphView(w,d){
 return `<section class="section-gap" id="ws-graphs"><div class="ws-graph-toolbar"><div class="tab-line">${[['sites','Стоимость и количество'],['tools','Типы инструмента'],['reasons','Причины списания']].map(([k,l])=>`<button class="${w.group===k?'active':''}" data-ws-group="${k}">${esc(l)}</button>`).join('')}</div><div class="field"><label>Год инвентаризации</label><select data-ws-filter="graphYear">${[...new Set([...d.reportYears,d.graphYear])].sort().map(y=>option(y,y,d.graphYear)).join('')}</select></div><label class="small"><input type="checkbox" data-ws-values${w.showValues?' checked':''}> Показывать значения</label></div><p class="small muted">— нет данных · 0 подтверждён данными · * неполные данные. ${esc(d.graphScope)}.</p><details class="small"><summary>Правила расчёта и выгрузки</summary><p>Сначала квартальные суммы, затем разницы. Итог года — IV − I. Для разницы нужны оба периода. Выгрузка реестра содержит полные ведомости; выгрузка открытой ведомости всегда содержит все её действующие позиции. Все серии выбранного отбора показаны одновременно.</p>${w.filters.reportPeriod?'<p>Выбран один квартал. Для сравнения откройте весь год.</p>':''}</details>${window.WriteoffStatementCharts.render(d.graphs,{group:w.group,showValues:w.showValues})}</section>`;
}

function detailView(w,d){
 return `${heading('Ведомость списаний','',btn('Назад к реестру','back')+(manager()?btn('Добавить строку','add','',true):'')+(isOwner()?`<details class="ws-menu"><summary>Действия ведомости</summary><div>${btn('Удалить ведомость','remove-statement',`data-ws-statement="${d.id}"`)}</div></details>`:''))}
 <section class="card"><div class="ws-statement-header"><div><small>Объект</small><strong>${esc(d.siteName)}</strong></div><div><small>Акт</small><strong>${esc(d.document)}</strong></div><div><small>Дата инвентаризации</small><strong>${esc(fmtDate(d.date))}</strong></div><div><small>Квартал инвентаризации</small><strong>${d.reportPeriods.filter(Boolean).map(esc).join(', ')||'Не определён: проверьте дату акта'}</strong></div></div>${d.periodMismatch?'<p class="notice warn">Дата акта и отчётный квартал различаются; оба значения сохранены.</p>':''}<div class="ws-totals">${Object.entries(SHORT_METRICS).map(([k,l])=>`<div><small>${esc(l)}</small><strong>${metricCell(d.metrics,k)}</strong></div>`).join('')}</div>${d.reviewRows?`<p class="notice warn">${d.reviewRows} позиций требует сверки. ${btn(w.reviewOnly?'Все позиции':'Показать позиции для сверки','review-rows')}</p>`:''}<div class="actions-row">${btn('Ведомость XLSX','export-detail','data-ws-ext="xlsx"')}${btn('CSV','export-detail','data-ws-ext="csv"')}${btn('История версий','history')}</div></section>
 <section class="card section-gap"><div class="ws-position-wrap"><table class="table ws-position-table"><colgroup><col style="width:28%"><col style="width:8%">${'<col style="width:16%">'.repeat(4)}</colgroup><thead><tr>${['Инструмент / причина','Кол-во','Первонач., ₽','Остаточн., ₽','К возмещ., ₽','Возмещено, ₽'].map(l=>'<th>'+esc(l)+'</th>').join('')}</tr></thead><tbody>${d.rows.map(r=>positionListRow(r)).join('')}</tbody></table></div><div class="ws-position-cards">${d.rows.map(r=>positionMobile(r)).join('')}</div>${paging(d.page,d.limit,d.totalRows,'detail-page')}</section>`;
}


 function positionLinks(r){
  const found=[];for(const raw of String((r.decision||'')+'\n'+(r.comment||'')).match(/https?:\/\/[^\s<>"']+/g)||[]){
   try{const u=new URL(raw.replace(/[),.;]+$/,''));if(!['http:','https:'].includes(u.protocol)||u.username||u.password)continue;
    if(!found.some(x=>x.href===u.href))found.push({href:u.href,label:/bitrix/i.test(u.hostname)&&/tasks|task\/|taskId/i.test(u.pathname+u.search)?'Задача Битрикс24':u.hostname});
   }catch{}
  }return found;
 }
 function positionSummary(r){
  const comment=String(r.comment||'').replace(/https?:\/\/[^\s<>"']+/g,'').trim(),status=String(r.investigation||'').trim();
  const tone=/^(завершено|закрыто|расследование завершено)$/i.test(status)?'success':/^(в работе|в процессе|расследуется)$/i.test(status)?'progress':'neutral';
  return [status?'<span class="ws-status '+tone+'">'+esc(status)+'</span>':'',...positionLinks(r).map(l=>'<a href="'+attr(l.href)+'" target="_blank" rel="noopener noreferrer">'+esc(l.label)+'</a>'),comment?'<span class="ws-comment-preview">'+esc(comment.length>160?comment.slice(0,160)+'…':comment)+'</span>':''].filter(Boolean).join('<span aria-hidden="true"> · </span>');
 }
 function positionAttributes(r){return ' tabindex="0" role="button" aria-label="Открыть позицию: '+attr(r.toolType)+'" data-ws-position="'+attr(r.id)+'" data-ws-position-open="'+attr(r.id)+'"'}
 function positionListRow(r){return '<tr class="ws-position-open"'+positionAttributes(r)+'><td><strong>'+esc(r.toolType)+'</strong><small>'+esc(r.reason||'')+'</small></td>'+Object.keys(SHORT_METRICS).map(k=>'<td class="ws-number">'+format(r[k],k)+'</td>').join('')+'</tr>'+(positionSummary(r)?'<tr class="ws-position-summary" data-ws-position-open="'+attr(r.id)+'"><td colspan="6">'+positionSummary(r)+'</td></tr>':'')}
 function positionMobile(r){return '<article class="card ws-position-open"'+positionAttributes(r)+'><h3>'+esc(r.toolType)+'</h3><p>'+esc(r.reason||'')+'</p><dl class="ws-card-totals">'+Object.entries(SHORT_METRICS).map(([k,l])=>'<div><dt>'+esc(l)+'</dt><dd>'+format(r[k],k)+'</dd></div>').join('')+'</dl>'+(positionSummary(r)?'<div class="ws-position-summary">'+positionSummary(r)+'</div>':'')+'</article>'}
 async function positionDialog(row){
  if(!row)return;
  const account=identity();let caps;try{caps=await request('/api/writeoff-statements/capabilities')}catch(error){toast(error.message,true);return}
  if(account!==identity())return;
  state.cache.set(identity()+'|'+db.revision+'|/api/writeoff-statements/capabilities',caps);state.positionId=row.id;state.positionSourceId=row.sourceId;state.positionScroll=scrollY;
  const order=['toolType','quantity','cost','residual','reason','responsible','investigation','decision','reimbursable','reimbursed','comment','decisionType','caseCategory','sourceId','date','site','document'];
  openModal('<div id="ws-position-dialog"><dl class="ws-details-grid">'+order.map(k=>'<div data-ws-source-field="'+k+'"><dt>'+esc(FIELDS[k])+'</dt><dd class="ws-long-text">'+(['decision','comment'].includes(k)?window.WriteoffStatement.text(row[k]):Object.hasOwn(SHORT_METRICS,k)?format(row[k],k):esc(row[k]??'—'))+'</dd></div>').join('')+'<div><dt>Источник / автор / время</dt><dd>'+esc(row.origin)+' · '+esc(row.authorId||'')+' · '+esc(row.recordedAt||'')+'</dd></div></dl></div>','Позиция ведомости','Все исходные поля сохранены',true,(manager()?btn('Изменить','position-edit'):'')+(isOwner()?btn('Удалить строку','position-remove'):'')+btn('Закрыть','position-close'));
 }

 function panel(site=''){
  const w=workspace(site),{data:d,error}=dataset(w);
  if(w.selected)return d?detailView(w,d):heading('Ведомость списаний','',btn('Назад к реестру','back'))+`<section class="card${error?' notice warn':''}">${error?esc(error):'Открываем ведомость…'}</section>`;
  const top=heading(site?'Списания по инвентаризациям объекта':'Аналитика списаний','Одна ведомость — один объект, дата акта и обозначение документа',`${manager()?btn('Создать ведомость','create','',true)+btn('Загрузить отчёт XLSX','import'):''}${btn('Реестр XLSX','export-register','data-ws-ext="xlsx"')}${btn('CSV','export-register','data-ws-ext="csv"')}`);
  if(d&&w.restoreScroll){w.restoreScroll=false;requestAnimationFrame(()=>scrollTo(0,w.scroll))}
  return `${top}<div data-wo-panel>${w.tab==='deleted'?'':filters(w,d)}<div class="tab-line"><button data-ws-tab="register" class="${w.tab==='register'?'active':''}">Реестр списаний по инвентаризациям</button><button data-ws-tab="graphs" class="${w.tab==='graphs'?'active':''}">Графики</button>${isOwner()?`<button data-ws-tab="deleted" class="${w.tab==='deleted'?'active':''}">Удалённые</button>`:''}</div>${error?`<p class="notice warn">${esc(error)} ${btn('Повторить','reload')}</p>`:!d?'<section class="card section-gap">Загружаем реестр…</section>':w.tab==='register'?registry(w,d):w.tab==='deleted'?deletedView(w,d):graphView(w,d)}</div>`;
 }
 const baseHeader=header;
 header=function(){const html=baseHeader();return allowed()?html.replace(/<button class="nav-item[^"]*" data-nav="inventory">[\s\S]*?<\/button>/,''):html};
 const baseReports=renderReports;
 renderReports=function(){
  if(!allowed())return baseReports();
  syncOwner();return `<div class="tab-line"><button data-ws-other="0" class="${!state.other?'active':''}">Аналитика списаний</button><button data-ws-other="1" class="${state.other?'active':''}">Остальные отчёты</button></div>`+(state.other?baseReports():panel());
 };
 const ledgerBaseRender=render;
 render=function(){ledgerBaseRender();if(allowed()&&ui.page==='reports'&&!state.other)document.querySelectorAll('[data-action="report-xlsx"],[data-action="report-pdf"]').forEach(el=>el.remove())};
 const baseSites=renderSites;
 renderSites=function(){
  if(allowed()&&ui.siteId&&workspace(ui.siteId).selected)return panel(ui.siteId);
  const html=baseSites();if(!allowed()||!ui.siteId)return html;
  const w=workspace(ui.siteId);if(w.selected)return panel(ui.siteId);
  const root=document.createElement('div');root.innerHTML=html;
  for(const card of root.querySelectorAll('.stat-card')){
   if(['Инвентаризаций','Сумма недостач'].includes(card.querySelector('.stat-label')?.textContent))card.remove();
  }
  const primary=(db.inventories||[]).filter(i=>i.siteId===ui.siteId);
  for(const title of root.querySelectorAll('.card-title')){
   if(title.textContent==='История инвентаризаций'){
    if(!primary.length)title.closest('section')?.remove();
    else title.textContent='Первичные документы инвентаризаций';
   }
  }
  const block=document.createElement('div');block.className='section-gap';block.innerHTML=panel(ui.siteId);
  const history=root.querySelector('#site-passport-history');if(history)history.before(block);else root.append(block);
  return root.innerHTML;
 };
 const baseOverview=renderOverview;
 renderOverview=function newOverview(){
 const html=baseOverview();if(!allowed())return html;syncOwner();
 const {data:d,error}=cached('/api/writeoff-statements-overview?year='+state.overviewYear);
 const root=document.createElement('div');root.innerHTML=html;
 const target=[...root.querySelectorAll('.stat-card')].find(x=>['Недостачи по пересчётам','Сумма недостач'].includes(x.querySelector('.stat-label')?.textContent));
 if(target){
  const grid=target.closest('.grid');target.remove();grid.classList.remove('grid-4');grid.classList.add('grid-3','ws-overview-primary');
  const years=[...new Set([new Date().getFullYear(),state.overviewYear,...(d?.years||[])])].sort((a,b)=>b-a);
  grid.insertAdjacentHTML('afterend',`<section class="card ws-overview-strip section-gap"><div class="card-title-row"><h3 class="card-title">Списания по инвентаризациям</h3><div class="field"><label>Год инвентаризации</label><select data-ws-overview-year>${years.map(y=>option(y,y,state.overviewYear)).join('')}</select></div></div>${error?`<p role="alert">${esc(error)}</p>`:d?`<div class="ws-overview-amounts">${[['Недостача · первоначальная стоимость',d.shortage,'cost'],['Недостача · остаточная стоимость',d.shortage,'residual'],['К возмещению',d.metrics,'reimbursable'],['Фактически возмещено',d.metrics,'reimbursed']].map(([label,m,k])=>`<button class="link ws-overview-amount" data-ws-overview><small>${esc(label)}</small><strong class="${k==='reimbursed'?'ws-paid':''}">${d.hasData?metricCell(m,k):'Нет данных'}</strong></button>`).join('')}</div><p class="small muted">По инвентаризациям ${state.overviewYear} года, включая поздние возвраты. ${d.reviewRows?`<button class="link" data-ws-review>${d.reviewRows} позиций требует сверки</button>`:''}</p>`:'<p>Загружаем данные…</p>'}</section>`);
 }
 return root.innerHTML;
};
 function cellInput(k,v,index){
  if(['decision','comment'].includes(k))return `<textarea data-ws-row="${index}" data-ws-field="${k}" maxlength="4000">${esc(v??'')}</textarea>`;
  return `<input data-ws-row="${index}" data-ws-field="${k}" value="${attr(v??'')}" ${Object.keys(METRICS).includes(k)?'inputmode="decimal"':''} maxlength="${['decision','comment'].includes(k)?4000:500}" ${['decisionType','toolType','quantity','cost'].includes(k)?'required':''}>`;
 }
 function editorRows(){
  const e=state.editor;if(!e)return;
  const editable=Object.keys(FIELDS).filter(k=>!['sourceId','site','date','document'].includes(k));
  return e.rows.map((r,i)=>`<fieldset class="ws-edit-row" ${e.frozen?'disabled':''}><legend>Позиция ${i+1}</legend><div class="form-grid">${editable.map(k=>`<div class="field"><label>${esc(FIELDS[k])}${['decisionType','toolType','quantity','cost'].includes(k)?' *':''}</label>${cellInput(k,r[k],i)}</div>`).join('')}</div>${e.rows.length>1&&!e.recordId?btn('Убрать несохранённую позицию','drop-edit-row',`data-ws-index="${i}"`):''}</fieldset>`).join('');
 }
 function renderEditor(){
  const e=state.editor,site=e.header.siteId;
  openModal(`<form id="ws-editor"><div class="notice">${e.recordId?'Изменить строку':e.statementId?'Добавить строку в ведомость':'Создать ведомость'}. Первичная инвентаризация, опись и пересчёт не создаются.</div><fieldset ${e.statementId&&!e.periodChoice?'disabled':''}><div class="form-grid"><div class="field"><label>Объект *</label><select id="ws-site" required ${e.siteLocked||e.statementId?'disabled':''}>${option('','Выберите объект',site)}${db.sites.map(s=>option(s.id,s.name,site)).join('')}</select></div><div class="field"><label>Дата инвентаризации / акта *</label><input ${e.statementId?'disabled':''} type="date" id="ws-date" value="${attr(e.header.date||'')}" required></div><div class="field"><label>Акт *</label><input ${e.statementId?'disabled':''} id="ws-document" value="${attr(e.header.document||'')}" maxlength="500" required></div><div class="field"><label>Квартал инвентаризации</label><input id="ws-period" value="${attr(e.header.reportPeriod||'')}" readonly><small>Определяется по дате акта.</small></div></div></fieldset><div id="ws-editor-rows">${editorRows()}</div><div id="ws-editor-totals" class="notice section-gap"></div><div id="wo-feedback" role="alert"></div><div id="ws-conflict"></div></form>`,e.recordId?'Изменить строку':e.statementId?'Добавить строку в ведомость':'Создать ведомость','Исходные версии и история сохраняются',true,`${btn('Отмена','cancel-edit')}${!e.recordId?btn('Добавить строку','more-edit-row'):''}${btn(e.frozen?'Повторить ту же отправку':'Сохранить ведомость','save-editor','',true)}`);
  updateEditorTotals();
 }
 function captureEditor(){
  const e=state.editor;if(!e)return;
  for(const k of ['site','date','document','period']){
   const el=document.getElementById('ws-'+k);if(el)e.header[{site:'siteId',date:'date',document:'document',period:'reportPeriod'}[k]]=el.value;
  }
  for(const el of document.querySelectorAll('[data-ws-row][data-ws-field]'))e.rows[Number(el.dataset.wsRow)][el.dataset.wsField]=el.value;
 }
 function updateEditorTotals(){
  const e=state.editor,target=document.getElementById('ws-editor-totals');if(!e||!target)return;
  function fixed(v,k){
   const text=String(v).trim().replace(/\s/g,'').replace(',','.');
   const match=/^(\d+)(?:\.(\d+))?$/.exec(text);
   if(!match||(match[2]||'').length>(k==='quantity'?6:4))return null;
   return BigInt(match[1])*1000000n+BigInt((match[2]||'').padEnd(6,'0'));
  }
  function display(n,k){
   const whole=n/1000000n,frac=(n%1000000n).toString().padStart(6,'0').replace(/0+$/,'');
   return whole.toLocaleString('ru-RU')+(frac?','+frac:'')+(k==='quantity'?'':' ₽');
  }
  target.textContent='Предварительные итоги введённых позиций: '+Object.entries(METRICS).map(([k,l])=>{
   const rows=e.rows.filter(r=>String(r.decisionType).trim().toLowerCase()==='списание');
   const values=rows.map(r=>r[k]).filter(v=>v!==''&&v!=null).map(v=>fixed(v,k));
   const known=values.filter(v=>v!==null),sum=known.reduce((n,v)=>n+v,0n);
   const ambiguous=k!=='quantity'&&k!=='cost'&&k!=='residual'&&e.rows.some(r=>String(r.decisionType).trim().toLowerCase()!=='списание'&&r[k]!==''&&r[k]!=null);
   return l+': '+(known.length?display(sum,k):'—')+(known.length<rows.length||ambiguous?' · неполно / требуется сверка':'');
  }).join(' · ');
 }
 function openEditor(w,row=null){
  if(!manager())return;
  const d=dataset(w).data;
  state.editor={siteLocked:!!w.site,statementId:w.selected,revision:d?.revision||'',periodChoice:!!(w.selected&&!row&&d?.reportPeriods?.length>1),recordId:row?.id||null,lineage:row?._lineage||null,
   operationId:crypto.randomUUID().replaceAll('-',''),header:{siteId:w.site||d?.siteId||'',date:d?.date||today(),document:d?.document||'',reportPeriod:row?.reportPeriod||(w.selected&&d?.reportPeriods?.length>1?'':d?.reportPeriods?.[0])||(!w.selected?today().slice(0,4)+'-Q'+(Math.floor((Number(today().slice(5,7))-1)/3)+1):'')},
   rows:[row?Object.fromEntries(Object.keys(FIELDS).filter(k=>!['sourceId','site','date','document'].includes(k)).map(k=>[k,row[k]??''])):{decisionType:'Списание',quantity:'',cost:'',toolType:''}],payload:null,frozen:false};
  renderEditor();
 }
 async function saveEditor(){
  const e=state.editor;if(!e||state.busy)return;
  if(pending||sending)throw Error('Сначала завершите неподтверждённую отправку других изменений');
  if(!e.payload){captureEditor();const form=document.getElementById('ws-editor');if(!form.reportValidity())return;
   e.payload={operationId:e.operationId,expectedRevision:e.revision,header:e.header,rows:e.rows.map(r=>({...r,...(e.recordId?{recordId:e.recordId}:{})}))};
  }
  busy(true);e.frozen=true;
  for(const el of document.querySelectorAll('#ws-editor fieldset'))el.disabled=true;
  try{
   const result=await post('/api/writeoff-statements'+(e.statementId?'/'+e.statementId:''),e.payload);
   const w=current();w.selected=result.id;w.target={id:result.id,siteId:e.header.siteId,date:e.header.date,document:e.header.document};state.editor=null;closeModal();await changed();if(e.recordId&&state.positionId){const fresh=await request('/api/writeoff-statements/'+w.selected+'?'+params(w,true));positionDialog(fresh.rows.find(r=>r.sourceId===state.positionSourceId));}toast('Ведомость сохранена. Итоги и графики обновлены.');
  }catch(error){
   if([409,422,403,404].includes(error.status)){e.frozen=false;e.payload=null;e.operationId=crypto.randomUUID().replaceAll('-','');for(const el of document.querySelectorAll('.ws-edit-row'))el.disabled=false;const headerFields=document.querySelector('#ws-editor>fieldset');if(headerFields)headerFields.disabled=!!e.statementId&&!e.periodChoice;}
   let message=esc(error.message);
   if(Array.isArray(error.detail))message+='<ul>'+error.detail.map(f=>`<li>${esc((f.loc||[]).slice(1).join(' → '))}: ${esc(f.msg||'Проверьте значение')}</li>`).join('')+'</ul>';
   if(Array.isArray(error.detail?.fields))message+='<ul>'+error.detail.fields.map(f=>`<li>${esc(f.field)}: ${esc(f.reason)}</li>`).join('')+'</ul>';
   if(error.detail?.statementId)message+=`<p>${btn('Открыть существующую ведомость','open-existing',`data-ws-id="${error.detail.statementId}"`)}</p>`;
   if(error.status===409&&e.statementId)message+=`<p>${btn('Сверить актуальную версию','review-conflict')}</p>`;
   if(e.frozen)message+=' Отправка не подтверждена. Ввод сохранён; повторите ту же отправку.';
   feedback(message,true);toast(error.message,true);
  }finally{busy(false)}
 }
 async function conflictReview(){
  const e=state.editor,d=await request('/api/writeoff-statements/'+e.statementId+'?limit=100');
  const row=e.recordId?d.rows.find(r=>r.id===e.recordId||r._lineage&&r._lineage===e.lineage):null;
  if(e.recordId&&!row)throw Error('Позиция заменена или находится на другой странице. Скопируйте ввод и откройте актуальную позицию для сверки.');
  e.review={revision:d.revision,recordId:row?.id};
  const target=document.getElementById('ws-conflict');target.innerHTML=`<div class="notice warn"><strong>Ваш ввод остаётся в форме.</strong><p>Актуальная позиция для сравнения:</p><pre class="ws-long-text">${esc(JSON.stringify(row?Object.fromEntries(Object.keys(FIELDS).map(k=>[FIELDS[k],row[k]])):d.metrics,null,2))}</pre>${btn('Сверка выполнена — использовать актуальную версию','accept-conflict')}</div>`;
 }
   function feedback(html,bad=false){
    const el=document.getElementById('wo-feedback');if(el)el.innerHTML=`<div class="notice${bad?' warn':''}">${html}</div>`;
    if(ui.modal&&document.querySelector('.modal-body'))ui.modal.content=document.querySelector('.modal-body').innerHTML;
  }
  function busy(value){state.busy=value;for(const el of document.querySelectorAll('[data-wo-action]'))if(el.closest('.modal'))el.disabled=value}
  async function exclusive(action){if(state.busy)return;busy(true);try{await action()}catch(e){feedback(esc(e.message),true);toast(e.message,true)}finally{busy(false)}}
  async function waitJob(id){
    for(let n=0;n<180;n++){
      const job=await request('/api/decision-imports/'+id);
      if(!['uploading','inspecting','checking','committing'].includes(job.status)){state.job=job;return job}
      await new Promise(resolve=>setTimeout(resolve,600));
    }
    throw Error('Обработка продолжается. Закройте окно и откройте импорт снова: текущая задача будет восстановлена.');
  }
  function importDialog(job){
    const s=job?.settings||{sheet:0,headerRow:1,firstRow:2,lastRow:100000,reportPeriod:'',mapping:{},allowCached:false,siteAliases:{}},year=new Date().getFullYear();
    const body=`<div class="notice">Только построчный «Отчёт по списаниям». «Аналитика инвентаризаций» — образец результата, её загружать нельзя. Запись выполняется после сверки и подтверждения.</div>${job?`<p class="small">${esc(job.name)} · ${esc(job.status)}</p>`:'<div class="field section-gap"><label>Файл XLSX до 30 МБ</label><input id="wo-file" type="file" accept=".xlsx"></div>'}<div class="form-grid section-gap"><div class="notice">Период каждой позиции определяется по дате её акта.</div>${job?`<div class="field"><label>Лист</label><select id="wo-sheet">${job.sheets.map((x,i)=>option(i,x.name,s.sheet)).join('')}</select></div>${[['headerRow','Заголовки: строка'],['firstRow','Первая строка данных'],['lastRow','Последняя строка данных']].map(([k,v])=>`<div class="field"><label>${v}</label><input type="number" id="wo-${k}" min="1" max="100000" value="${s[k]}"></div>`).join('')}<div class="field"><label>Только документ (для замещения одного акта)</label><input id="wo-document" value="${attr(s.sourceDocument||'')}" placeholder="Пусто — все строки диапазона"></div>`:''}</div><label class="small section-gap" style="display:block"><input id="wo-cached" type="checkbox"${s.allowCached?' checked':''}> Разрешить сохранённые результаты формул (проверить в Excel)</label><div id="wo-mapping">${job?.headers?mappingHtml(job):''}</div><div id="wo-aliases">${job&&(job.unknownSites?.length||Object.keys(job.settings?.siteAliases||{}).length)?aliasesHtml(job):''}</div><div id="wo-feedback" class="section-gap"></div>`;
    openModal(body,'Импорт отчёта по списаниям','Предварительный просмотр не изменяет рабочие записи',true,`${btn('Закрыть','close')}${job?btn('Отменить задачу','cancel'):''}${btn(job?'Проверить строки':'Загрузить и распознать','preview','',true)}${job?.status==='ready'?btn('Сохранить ведомости','commit','',true)+btn('Сверка ведомостей','replace'):''}`);
    if(job&&['ready','invalid','mapping','error','done'].includes(job.status))showPreview(job);
  }
  function mappingHtml(job){return `<details class="section-gap"${job.status==='mapping'?' open':''}><summary>Сопоставление 17 полей</summary><div class="form-grid">${Object.entries(FIELDS).map(([k,label])=>`<div class="field"><label>${esc(label)}</label><select data-wo-map="${k}">${option('','Не импортировать',job.mapping?.[k])}${Object.entries(job.headers||{}).map(([col,name])=>option(col,col+' · '+name,job.mapping?.[k])).join('')}</select></div>`).join('')}</div></details>`}
  function aliasesHtml(job){
    const aliases={...job.settings?.siteAliases};for(const name of job.unknownSites||[])if(!aliases[name])aliases[name]=state.importOptions.suggestedAliases[name]||'';
    return `<div class="notice warn section-gap">Подтвердите связь с существующими объектами. Новые объекты не создаются.</div><div class="form-grid">${Object.entries(aliases).map(([name,id])=>`<div class="field"><label>${esc(name)}</label><select data-wo-alias="${attr(name)}">${option('','Выберите объект',id)}${state.importOptions.sites.map(s=>option(s.id,s.name,id)).join('')}</select></div>`).join('')}</div><label><input id="wo-alias-confirm" type="checkbox"> Сопоставления проверены и подтверждены</label>`;
  }
  function showPreview(job){
    const s=job.summary||{},errors=job.errors||[];
    feedback(`${job.message?`<p>${esc(job.message)}</p>`:''}<p>Принято ${job.accepted||0}; ошибок строк ${job.rejected||0}; пустых ${job.skipped||0}; вне выбранного документа ${job.excludedDocumentRows||0}.</p>${s.rows!=null?`<p>Количество: ${format(s.quantity,'quantity')}; стоимость: ${format(s.cost,'cost')}; остаточная: ${format(s.residual,'residual')}. К возмещению: ${format(s.reimbursable,'cost')}; фактически возмещено: ${format(s.reimbursed,'cost')}. Нулевых строк: ${s.zeroQuantityRows}. Ведомостей: ${s.statements??s.documents}.</p>`:''}${job.warning?`<p>${esc(job.warning)}</p>`:''}${job.excelRoundingCells?`<p>Устранена погрешность хранения чисел Excel в ${job.excelRoundingCells} ячейках (до 0,00000001 ₽). Исходные значения сохранены.</p>`:''}${errors.length?`<p>${btn('Скачать все ошибки CSV','errors')}</p><div class="table-wrap"><table class="table"><thead><tr><th>Лист / ячейка</th><th>Причина / исправление</th></tr></thead><tbody>${errors.map(e=>`<tr><td>${esc(e.sheet||job.sheets?.[job.settings?.sheet||0]?.name)} · ${esc(e.column)}${e.row}</td><td>${esc(e.reason)}<br>${esc(e.fix)}</td></tr>`).join('')}</tbody></table></div>`:''}${job.rows?.length?`<details open><summary>Первые ${job.rows.length} принятых строк из ${job.accepted}</summary><div class="table-wrap"><table class="table"><thead><tr><th>Строка</th>${Object.values(FIELDS).map(v=>`<th>${esc(v)}</th>`).join('')}</tr></thead><tbody>${job.rows.map(r=>`<tr><td>${r.row}</td>${Object.keys(FIELDS).map(k=>`<td>${esc(r[k]??'—')}</td>`).join('')}</tr>`).join('')}</tbody></table></div></details>`:''}`,job.status==='error'||job.status==='invalid');
  }
  async function openImport(){
    syncOwner();state.importOptions=await request('/api/writeoff-analytics/import-options');
    const current=await request('/api/decision-imports');state.job=current;importDialog(current);
  }
  async function preview(){
    let job=state.job;
    if(!job){
      const file=document.getElementById('wo-file')?.files[0],period='';
      if(!file)throw Error('Выберите построчный XLSX');
      if(file.size>30*1024*1024)throw Error('Файл больше 30 МБ');
      const upload=await request('/api/decision-imports',{method:'POST',headers:{'X-KSU-Filename':encodeURIComponent(file.name),'Content-Type':'application/octet-stream'},body:file});
      job=await waitJob(upload.id);job.settings={sheet:Math.max(0,job.sheets.findIndex(s=>s.name==='Ввод_списаний')),headerRow:1,firstRow:2,lastRow:100000,reportPeriod:period,allowCached:document.getElementById('wo-cached').checked,mapping:{},siteAliases:{}};
      importDialog(job);if(job.status==='error')return;
    }
    const settings={sheet:Number(document.getElementById('wo-sheet').value),headerRow:Number(document.getElementById('wo-headerRow').value),firstRow:Number(document.getElementById('wo-firstRow').value),lastRow:Number(document.getElementById('wo-lastRow').value),reportPeriod:'',sourceDocument:document.getElementById('wo-document').value.trim(),allowCached:document.getElementById('wo-cached').checked,mapping:{},siteAliases:{},aliasesConfirmed:false};
    for(const el of document.querySelectorAll('[data-wo-map]'))if(el.value)settings.mapping[el.dataset.woMap]=el.value;
    // Selecting a different sheet/header requests fresh automatic detection.
    if(settings.sheet!==(job.settings?.sheet||0)||settings.headerRow!==(job.settings?.headerRow||1))settings.mapping={};
    for(const el of document.querySelectorAll('[data-wo-alias]')){if(!el.value)throw Error('Сопоставьте все неизвестные объекты');settings.siteAliases[el.dataset.woAlias]=el.value}
    settings.aliasesConfirmed=!!document.getElementById('wo-alias-confirm')?.checked;
    if(Object.keys(settings.siteAliases).length&&!settings.aliasesConfirmed)throw Error('Подтвердите сопоставление объектов');
    await post('/api/decision-imports/'+job.id+'/preview',settings);job=await waitJob(job.id);importDialog(job);
  }
 async function importCommit(){
  const j=state.job;if(j?.status!=='ready')throw Error('Нужна успешная проверка без ошибок');
  if(j.statementPlan?.confirmationRequired||!j.statementPlan?.ready)return comparisonDialog(1);
  await post('/api/decision-imports/'+j.id+'/commit',{});const done=await waitJob(j.id);
  if(done.status!=='done')throw Error(done.message||'Запись не подтверждена');
  closeModal();state.job=null;await changed();toast(done.duplicate?'Этот импорт уже учтён. Ручные правки сохранены.':'Ведомости записаны; реестр и графики обновлены.');
 }
 async function comparisonDialog(page=1){
  const j=state.job,c=await request(`/api/decision-imports/${j.id}/statement-comparison?page=${page}&limit=50`);state.comparisonPage=page;
  const counts=c.plan.counts;state.comparisonDirty=false;
  openModal(`<div class="notice">Новых ${counts.added||0}; изменённых ${counts.changed||0}; совпавших ${counts.unchanged||0}; неоднозначных ${counts.ambiguous||0}. Незагруженные и ручные позиции не удаляются. Изменённые вручную по умолчанию сохраняются.</div><div class="table-wrap"><table class="table"><thead><tr><th>Строка / акт</th><th>Было → стало</th><th>Действие</th></tr></thead><tbody>${c.rows.map(r=>`<tr><td>${r.row} · ${esc(r.after.document)}<br>${esc(r.after.date)}<br>${esc(r.after.toolType)}</td><td>${esc(r.kind==='deleted'?'Ранее удалено':r.kind)}${r.fields?.length?'<br>'+r.fields.map(f=>esc(FIELDS[f]||f)).join(', '):''}<div class="ws-long-text">${r.fields?.map(f=>`${esc(FIELDS[f]||f)}: ${esc(r.before?.[f]??'—')} → ${esc(r.after[f]??'—')}`).join('<br>')||''}</div></td><td>${['changed','ambiguous'].includes(r.kind)?`<select data-ws-choice="${r.row}">${option('','Выберите действие','')}${r.candidates.map(p=>option('keep:'+p.id,'Сохранить: '+p.toolType+' · '+p.sourceId,r.action==='keep'?'keep:'+r.oldId:'')).join('')}${r.candidates.map(p=>option('replace:'+p.id,'Заменить: '+p.toolType+' · '+p.sourceId,r.action==='replace'?'replace:'+r.oldId:'')).join('')}${option('add:','Добавить самостоятельной строкой',r.action==='add'?'add:':'')}</select>`:esc(r.kind==='deleted'?'Ранее удалено: только восстановление владельцем':r.kind==='unchanged'?'Сохранить действующую строку':'Добавить')}</td></tr>`).join('')}</tbody></table></div><div id="wo-feedback"></div>`,'Сверка ведомостей списаний','Объект, исходная дата и акт определяют ведомость; соседние акты сохраняются',true,`${btn('Назад','import-back')}${paging(c.page,c.limit,c.total,'comparison-page')}${btn('Применить выбранные соответствия','apply-matches')}${c.plan.ready?btn('Подтвердить актуальную сверку','confirm-statements','',true):''}`);
 }
 async function applyChoices(){
  for(const el of document.querySelectorAll('[data-ws-choice]')){
   if(!el.value)throw Error('Выберите действие для каждой спорной позиции');
   const [action,oldId]=el.value.split(':');state.choices[el.dataset.wsChoice]={action,oldId:oldId||null};
  }
  await post('/api/decision-imports/'+state.job.id+'/statement-compare',{choices:state.choices});
  const j=await waitJob(state.job.id);if(j.status!=='ready')throw Error(j.message);
  await comparisonDialog(state.comparisonPage);
 }

function deletedView(w,d){
 return `<section class="card section-gap" id="ws-deleted"><h3>Удалённые ведомости</h3>${d.rows.filter(r=>r.scope==='statement').map(r=>`<article class="ws-ledger-row"><strong>${esc(r.siteName)} · ${esc(fmtDate(r.date))} · ${esc(r.document)}</strong><p>${r.rowCount} позиций · ${esc(r.at)} · ${esc(r.actor)}</p><div class="ws-register-totals">${Object.entries(SHORT_METRICS).map(([k,l])=>`<div><small>${esc(l)}</small><strong>${metricCell(r.metrics,k)}</strong></div>`).join('')}</div>${isOwner()?btn('Восстановить','restore',`data-ws-operation="${r.operation}"`):''}</article>`).join('')||empty('Удалённых ведомостей нет')}</section>`;
}
async function removalDialog(key,rowId=null){
 if(!isOwner())throw Error('Действие доступно только владельцу');
 const d=await request('/api/writeoff-statements/'+key+'?limit=1'),r=rowId?dataset(current()).data?.rows.find(x=>x.id===rowId):null;
 if(rowId&&!r)throw Error('Обновите ведомость и выберите строку');
 const scope=!rowId||d.rowCount===1?'statement':'row',label=scope==='statement'?'Удалить ведомость':'Удалить строку';
 state.lifecycle={path:'/api/writeoff-statements/'+key+'/remove',body:{operationId:crypto.randomUUID().replaceAll('-',''),expectedRevision:d.revision,scope,...(scope==='row'?{recordId:rowId}:{})},scope};
 openModal(`<p><strong>${esc(d.siteName)} · ${esc(fmtDate(d.date))} · ${esc(d.document)}</strong></p>${r?`<p>${esc(r.toolType)} · ${format(r.quantity,'quantity')} · первоначальная ${format(r.cost,'cost')} · остаточная ${format(r.residual,'residual')}</p>`:''}${scope==='statement'?`<p>${d.rowCount} действующих позиций, включая скрытые фильтром и другие страницы.${rowId?' Это последняя строка: удаляется ведомость целиком.':''}</p><div class="ws-register-totals">${Object.entries(SHORT_METRICS).map(([k,l])=>`<div><small>${l}</small><strong>${metricCell(d.metrics,k)}</strong></div>`).join('')}</div>`:''}<p class="notice">Данные сохранятся в истории. Восстановление доступно только владельцу.</p><div id="wo-feedback" role="alert"></div>`,label,'Подтвердите выбранную операцию',true,btn('Отмена','cancel-lifecycle')+btn(label,'confirm-lifecycle','',true));
}
async function restoreDialog(operation){
 const list=await request('/api/writeoff-statements/deleted?site='+encodeURIComponent(current().site));
 const item=list.rows.find(r=>r.operation===operation);if(!item)throw Error('Операция уже восстановлена или не найдена');
 state.lifecycle={path:'/api/writeoff-statements/deleted/'+operation+'/restore',body:{operationId:crypto.randomUUID().replaceAll('-',''),expectedRevision:item.revision},scope:'restore'};
 openModal(`<p>${esc(item.siteName)} · ${esc(fmtDate(item.date))} · ${esc(item.document)}</p><p>Будут возвращены только ${item.rowCount} позиций выбранной операции. Ранее отдельно удалённые строки останутся удалёнными.</p><div id="wo-feedback"></div>`,'Восстановить выбранные данные','Без замещения действующих позиций',true,btn('Отмена','cancel-lifecycle')+btn('Восстановить','confirm-lifecycle','',true));
}
async function performLifecycle(){
 if(!state.lifecycle)return;
 const op=state.lifecycle;await post(op.path,op.body);const w=current();
 if(op.scope==='statement')w.selected=null;
 state.lifecycle=null;closeModal();await changed();toast(op.scope==='restore'?'Данные восстановлены':'Данные удалены из действующих итогов');
}
async function historyDialog(id){
 const h=await request('/api/writeoff-statements/'+id+'/history');
 openModal(h.rows.map(v=>`<article class="timeline-item"><strong>Версия ${v.number} · ${esc(v.reason)}</strong><small>${esc(v.created_at)} · ${esc(v.author_id)}</small><details><summary>Исходные и новые значения</summary><pre class="ws-long-text">${esc(JSON.stringify(v.summary,null,2))}</pre></details></article>`).join('')+h.deleted.filter(r=>r.scope==='row').map(r=>`<article class="timeline-item"><strong>Удалённая строка · ${esc(r.at)}</strong>${isOwner()?btn('Восстановить строку','restore',`data-ws-operation="${r.operation}"`):''}</article>`).join(''),'История версий ведомости','Исходные записи остаются неизменными',true,btn('Закрыть','close'));
}
 async function download(url){
  const r=await fetch(url,{credentials:'same-origin',headers:{'X-KSU-Expected-User':sessionUser.id}});
  if(!r.ok)throw Error('Не удалось сформировать выгрузку');
  const blob=await r.blob(),link=document.createElement('a'),href=URL.createObjectURL(blob);
  link.href=href;link.download=r.headers.get('Content-Disposition')?.match(/filename="?([^";]+)/)?.[1]||'instrakt-writeoff.xlsx';link.click();setTimeout(()=>URL.revokeObjectURL(href),30000);
 }
 function openStatement(w,id){const row=dataset(w).data?.rows?.find(r=>r.id===id);w.target=row?{id,siteId:row.siteId,date:row.date,document:row.document}:null;w.scroll=scrollY;w.selected=id;w.detailPage=1;w.reviewOnly=false;reload();scrollTo(0,0)}
 let narrowCharts=innerWidth<760;
 window.addEventListener('resize',()=>{const narrow=innerWidth<760;if(narrow===narrowCharts)return;narrowCharts=narrow;if(allowed()&&!ui.modal&&['reports','sites'].includes(ui.page)&&current().tab==='graphs')render()});
 document.addEventListener('keydown',e=>{if((e.key==='Enter'||e.key===' ')&&e.target.matches('[data-ws-position-open]')){e.preventDefault();positionDialog(dataset(current()).data.rows.find(r=>r.id===e.target.dataset.wsPositionOpen));return}if(e.key==='Enter'&&e.target.matches('article[data-ws-open]')){openStatement(current(),e.target.dataset.wsOpen)}});
 document.addEventListener('submit',e=>{if(e.target.id==='ws-editor'||e.target.id==='ws-filters'){e.preventDefault();if(e.target.id==='ws-editor')saveEditor().catch(x=>toast(x.message,true));else{const w=current();for(const el of e.target.querySelectorAll('[data-ws-filter]'))w.filters[el.dataset.wsFilter]=el.value;w.page=1;reload()}}});
 document.addEventListener('input',e=>{
  if(!state.editor||!e.target.closest('#ws-editor'))return;
  captureEditor();if(!state.editor.frozen){state.editor.payload=null;state.editor.operationId=crypto.randomUUID().replaceAll('-','')}
  updateEditorTotals();
 });
 document.addEventListener('change',e=>{
  if(!allowed())return;const el=e.target,w=current();
  if(el.matches('[data-ws-filter]')){
   w.filters[el.dataset.wsFilter]=el.value;if(el.dataset.wsFilter==='reportYear')delete w.filters.reportPeriod;
   if(el.dataset.wsFilter==='reportPeriod'&&el.value)w.filters.reportYear=el.value.slice(0,4);
   w.page=1;reload();
  }
  if(el.matches('[data-ws-choice]')){state.comparisonDirty=true;const confirm=document.querySelector('[data-wo-action="confirm-statements"]');if(confirm)confirm.disabled=true;feedback('Примените выбранные соответствия, затем подтвердите обновлённую сверку.')}
  if(el.matches('[data-ws-values]')){w.showValues=el.checked;render()}
  if(el.matches('[data-ws-matches]')){w.matchesOnly=el.checked;w.detailPage=1;reload()}
  if(el.matches('[data-ws-overview-year]')){state.overviewYear=Number(el.value);reload()}
  if(el.id==='ws-date'&&state.editor&&!state.editor.statementId){
   const v=el.value;if(v){state.editor.header.reportPeriod=v.slice(0,4)+'-Q'+(Math.floor((Number(v.slice(5,7))-1)/3)+1);document.getElementById('ws-period').value=state.editor.header.reportPeriod}
  }
 });
 document.addEventListener('click',e=>{
  if(!allowed())return;const w=current(),position=e.target.closest('[data-ws-position-open]');
  if(position&&!e.target.closest('a,button,input,select,textarea,summary')&&!getSelection()?.toString()){positionDialog(dataset(w).data.rows.find(r=>r.id===position.dataset.wsPositionOpen));return}
  const target=e.target.closest('[data-wo-action],[data-ws-open],[data-ws-tab],[data-ws-group],[data-ws-other],[data-ws-overview],[data-ws-review]');
  if(!target)return;
  if(e.target.closest('[data-ws-no-open]')&&!target.dataset.woAction)return;
  if(target.dataset.wsOther!=null){state.other=target.dataset.wsOther==='1';render();return}
  if(target.dataset.wsTab){w.tab=target.dataset.wsTab;render();return}
  if(target.dataset.wsGroup){w.group=target.dataset.wsGroup;w.seriesPage=0;render();return}
  if(target.dataset.wsOpen){openStatement(w,target.dataset.wsOpen);return}
  if(target.hasAttribute('data-ws-overview')||target.hasAttribute('data-ws-review')){
   const global=workspace('');global.filters={inventoryYear:state.overviewYear,...(target.hasAttribute('data-ws-review')?{recovery:'review'}:{})};global.selected=null;global.page=1;global.tab='register';state.other=false;navTo('reports');return;
  }
  const action=target.dataset.woAction;
  if(action==='save-editor'){saveEditor().catch(x=>toast(x.message,true));return}
  if(action==='create'){openEditor(w);return}
  if(action==='add'){openEditor(w);return}
  if(action==='position-close'){state.positionId=null;closeModal();scrollTo(0,state.positionScroll||0);return}
  if(action==='position-edit'){openEditor(w,dataset(w).data.rows.find(r=>r.id===state.positionId));return}
  if(action==='position-remove'){exclusive(()=>removalDialog(w.selected,state.positionId));return}
  if(action==='edit'){openEditor(w,dataset(w).data.rows.find(r=>r.id===target.dataset.wsId));return}
  if(action==='cancel-edit'){if(!state.busy&&confirm('Закрыть форму без сохранения введённых позиций?')){state.editor=null;closeModal()}return}
  if(action==='more-edit-row'){captureEditor();state.editor.rows.push({decisionType:'Списание',quantity:'',cost:'',toolType:''});renderEditor();return}
  if(action==='drop-edit-row'){captureEditor();state.editor.rows.splice(Number(target.dataset.wsIndex),1);renderEditor();return}
  if(action==='back'){w.selected=null;w.restoreScroll=true;reload();return}
  if(action==='review-rows'){w.reviewOnly=!w.reviewOnly;w.detailPage=1;reload();return}
  if(action==='toggle-row'){w.openRows=w.openRows||new Set();if(w.openRows.has(target.dataset.wsId))w.openRows.delete(target.dataset.wsId);else w.openRows.add(target.dataset.wsId);render();return}
  if(action==='series-page'){w.seriesPage=Math.max(0,(w.seriesPage||0)+Number(target.dataset.wsStep));render();return}
  if(action==='clear'){w.filters={};w.page=1;reload();return}
  if(action==='reload'){reload();return}
  if(action==='page'){w.page+=Number(target.dataset.wsStep);reload();return}
  if(action==='detail-page'){w.detailPage+=Number(target.dataset.wsStep);reload();return}
  if(action==='close'){if(!state.busy)closeModal();return}
  if(action==='accept-conflict'){const x=state.editor;x.revision=x.review.revision;if(x.recordId)x.recordId=x.review.recordId;x.payload=null;x.operationId=crypto.randomUUID().replaceAll('-','');feedback('Сверка принята. Проверьте ввод и сохраните ведомость.');return}
  if(action==='open-existing'){state.editor=null;closeModal();openStatement(w,target.dataset.wsId);return}
  if(action==='cancel-lifecycle'){if(!state.busy){state.lifecycle=null;closeModal()}return}
  exclusive(async()=>{
   if(action==='remove-row')await removalDialog(w.selected,target.dataset.wsId);
   if(action==='remove-statement')await removalDialog(target.dataset.wsStatement||w.selected);
   if(action==='restore')await restoreDialog(target.dataset.wsOperation);
   if(action==='confirm-lifecycle')await performLifecycle();
   if(action==='review-conflict')await conflictReview();
   if(action==='import'){state.choices={};await openImport()}
   if(action==='preview')await preview();
   if(action==='import-back')importDialog(state.job);
   if(action==='commit')await importCommit();
   if(action==='replace')await comparisonDialog(1);
   if(action==='comparison-page')await comparisonDialog(state.comparisonPage+Number(target.dataset.wsStep));
   if(action==='apply-matches')await applyChoices();
   if(action==='confirm-statements'){
    if(state.comparisonDirty)throw Error('Сначала примените выбранные соответствия');
    await post('/api/decision-imports/'+state.job.id+'/statement-confirm',{token:state.job.statementPlan.token});
    const done=await waitJob(state.job.id);if(done.status!=='done')throw Error(done.message);
    closeModal();state.job=null;await changed();toast('Сверка применена. Ведомости и графики обновлены.');
   }
   if(action==='cancel'){await request('/api/decision-imports/'+state.job.id,{method:'DELETE'});state.job=null;importDialog(null)}
   if(action==='errors')await download('/api/decision-imports/'+state.job.id+'/errors.csv');
   if(action==='export-register')await download(`/api/writeoff-statements/export.${target.dataset.wsExt}?${params(w)}`);
   if(action==='export-detail')await download(`/api/writeoff-statements/${w.selected}/export.${target.dataset.wsExt}?${params(w,true)}`);
   if(action==='history')await historyDialog(w.selected);
  });
 });
})();
