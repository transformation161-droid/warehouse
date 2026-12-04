/* Site passports share the existing cards, forms and server mutation/receipt boundary. */
'use strict';
let siteListState={query:'',status:'all'};
const passportLabels={name:'Название',code:'Код',address:'Адрес',storekeeper:'Кладовщик',storekeeperPhone:'Телефон кладовщика',pm:'Руководитель проекта',pmPhone:'Телефон РП',contacts:'Дополнительные контакты',comment:'Комментарий',isArchived:'Архив'};
function filteredSites(){
 const q=siteListState.query.trim().toLocaleLowerCase('ru');
 return db.sites.filter(s=>(siteListState.status==='all'||(siteListState.status==='archived')===!!s.isArchived)&&
  (!q||[s.name,s.code,s.address,s.storekeeper,s.pm,...(s.contacts||[]).map(c=>c.name)].join(' ').toLocaleLowerCase('ru').includes(q)))
  .sort((a,b)=>Number(!!a.isArchived)-Number(!!b.isArchived)||a.name.localeCompare(b.name,'ru'));
}
function siteListFilters(){return '<div class="card section-gap site-filterbar"><div class="field"><label for="site-search">Поиск объектов</label><input id="site-search" type="search" maxlength="500" value="'+attr(siteListState.query)+'" placeholder="Название, код, адрес, ФИО"></div><div class="field"><label for="site-status-filter">Статус</label><select id="site-status-filter">'+selectOptions([['all','Все'],['active','Активные'],['archived','Архивные']],siteListState.status)+'</select></div><span class="tiny muted" role="status">Найдено: '+filteredSites().length+'</span></div>'}
function visitSiteOptions(value,visit){return db.sites.filter(s=>!s.isArchived||visit?.siteId===s.id).map(s=>'<option value="'+attr(s.id)+'" '+(s.id===value?'selected':'')+'>'+esc(s.name)+(s.isArchived?' · В архиве':'')+'</option>').join('')}
function sitePhone(value){
 const dial=String(value||'').replace(/[^\d+*#,;]/g,'');
 return value&&dial?'<a class="link" href="tel:'+attr(dial)+'">'+esc(value)+'</a>':'<span class="muted">Не указан</span>';
}
function sitePassportSummary(s){
 if(ui.role!=='viewer'){
  const saved=siteHistoryCache.get(siteHistoryKey(s.id,s.version));
  if(saved)queueMicrotask(()=>{if(ui.siteId===s.id&&ui.role!=='viewer')updateSiteLastChange(saved.rows[0])});
 }
 const readable=ui.role!=='viewer';
 return '<section class="card site-passport"><div class="card-title-row"><div class="card-title">Паспорт объекта</div>'+pill(s.isArchived?'В архиве':'В работе',s.isArchived?'neutral':'green')+'</div><div class="meta-list section-gap"><div><small>Название</small><strong>'+esc(s.name)+'</strong></div><div><small>Код</small><strong>'+esc(s.code||'Не заполнен')+'</strong></div>'+
 (readable?'<div class="span2"><small>Адрес</small><strong>'+esc(s.address||'Не указан')+'</strong></div><div><small>Кладовщик</small><strong>'+esc(s.storekeeper||'Не указан')+'</strong>'+sitePhone(s.storekeeperPhone)+'</div><div><small>Руководитель проекта</small><strong>'+esc(s.pm||'Не указан')+'</strong>'+sitePhone(s.pmPhone)+'</div>':'')+'</div>'+
 (readable?'<div class="divider"></div><h3 class="small-heading">Дополнительные контакты</h3>'+((s.contacts||[]).map(c=>'<div class="passport-contact"><small>'+esc(c.position||'Должность не указана')+'</small><strong>'+esc(c.name)+'</strong>'+sitePhone(c.phone)+(c.note?'<p class="passport-text tiny">'+esc(c.note)+'</p>':'')+'</div>').join('')||'<p class="muted tiny">Не добавлены</p>')+'<div class="divider"></div><h3 class="small-heading">Комментарий</h3><p class="passport-text">'+esc(s.comment||'Не заполнен')+'</p><p class="tiny muted" id="passport-last-change">Последнее изменение: '+esc(new Date(s.updatedAt).toLocaleString('ru-RU'))+'</p><div class="page-actions section-gap"><button class="btn secondary" data-action="edit-site" data-id="'+attr(s.id)+'">'+icon('edit')+' Изменить паспорт</button><button class="btn secondary" data-action="site-archive" data-id="'+attr(s.id)+'">'+(s.isArchived?'Вернуть в работу':'В архив')+'</button></div>':'')+'</section>';
}
// In-memory only, scoped to the current account and record version. Shared renderers
// may rerender after analytics loads; keep audit rows and pagination stable.
const siteHistoryCache=new Map(),siteHistoryRequests=new Set();
function siteHistoryKey(id,version){return sessionUser.id+':'+id+':'+version}
function historyRowsMarkup(rows){
 return rows.map(r=>{
  const changed=Object.keys(passportLabels).filter(k=>stable(r.before?.[k])!==stable(r.after?.[k]));
  const value=x=>x===true?'Да':x===false?'Нет':Array.isArray(x)?x.map(c=>[c.position,c.name,c.phone,c.note].filter(Boolean).join(' · ')).join('\n'):String(x??'')||'Не заполнено';
  return '<article class="passport-history-entry"><strong>'+esc(r.actor)+'</strong> <time>'+esc(new Date(r.at).toLocaleString('ru-RU'))+'</time><p class="tiny muted">'+(r.operation==='create'?'Создание объекта':changed.length===1&&changed[0]==='isArchived'?(r.after.isArchived?'Архивирование':'Возврат в работу'):'Изменение паспорта')+'</p>'+changed.map(k=>'<div class="passport-change"><small>'+esc(passportLabels[k])+'</small><div class="passport-text"><span class="muted">'+esc(value(r.before?.[k]))+'</span><span aria-hidden="true"> → </span><strong>'+esc(value(r.after?.[k]))+'</strong></div></div>').join('')+'</article>';
 }).join('')||'<p class="muted">Изменений пока нет</p>';
}
function cachedHistoryMarkup(saved){
 return historyRowsMarkup(saved.rows)+(saved.more?'<button class="btn secondary" data-action="site-history-more" data-before="'+saved.rows.at(-1).seq+'">Показать ещё</button>':'');
}
function sitePassportHistory(s){
 if(ui.role==='viewer')return '';
 const saved=siteHistoryCache.get(siteHistoryKey(s.id,s.version));
 if(!saved)queueMicrotask(()=>loadSiteHistory(s.id,s.version));
 return '<section class="card section-gap" id="site-passport-history"><div class="card-title">История изменений паспорта</div><div id="site-history-content" role="status">'+(saved?cachedHistoryMarkup(saved):'Загрузка…')+'</div></section>';
}
async function loadSiteHistory(id,version,before=null){
 const account=sessionUser?.id;if(!account||sessionUser.role==='viewer')return;
 const key=siteHistoryKey(id,version),requestKey=key+':'+(before||'');
 if(siteHistoryRequests.has(requestKey))return;siteHistoryRequests.add(requestKey);
 try{
  const rows=await api('history?'+new URLSearchParams({collection:'sites',record_id:id,...(before?{before}:{} )}));
  if(sessionUser?.id!==account||sessionUser.role==='viewer'||ui.page!=='sites'||ui.siteId!==id||db.sites.find(s=>s.id===id)?.version!==version)return;
  const root=$('#site-history-content');if(!root)return;
  const previous=before?siteHistoryCache.get(key)?.rows||[]:[],seen=new Set(previous.map(r=>r.seq));
  const saved={rows:[...previous,...rows.filter(r=>!seen.has(r.seq))],more:rows.length===100};
  siteHistoryCache.set(key,saved);
  while(siteHistoryCache.size>10)siteHistoryCache.delete(siteHistoryCache.keys().next().value);
  root.innerHTML=cachedHistoryMarkup(saved);updateSiteLastChange(saved.rows[0]);
 }catch(error){if(sessionUser?.id===account&&ui.siteId===id&&$('#site-history-content'))$('#site-history-content').innerHTML='<p role="alert">'+esc(error.message)+'</p><button class="btn secondary" data-action="site-history-more">Повторить загрузку</button>'}
 finally{siteHistoryRequests.delete(requestKey)}
}
function updateSiteLastChange(row){
 if(row&&$('#passport-last-change'))$('#passport-last-change').textContent='Последнее изменение: '+new Date(row.at).toLocaleString('ru-RU')+' · '+row.actor;
}
function contactFields(c={}){
 return '<fieldset class="passport-contact-editor"><legend>Контактное лицо</legend><div class="form-grid"><div class="field"><label>Должность</label><input data-contact="position" maxlength="120" value="'+attr(c.position||'')+'"></div><div class="field"><label>ФИО / имя *</label><input data-contact="name" required maxlength="120" value="'+attr(c.name||'')+'"></div><div class="field"><label>Телефон</label><input type="tel" data-contact="phone" maxlength="80" value="'+attr(c.phone||'')+'"></div><div class="field"><label>Примечание</label><input data-contact="note" maxlength="1000" value="'+attr(c.note||'')+'"></div></div><button type="button" class="btn secondary" data-action="remove-site-contact">Удалить контакт</button></fieldset>';
}
editSite=function(id){
 if(!sessionUser||!['manager','inspector'].includes(sessionUser.role))return;
 const s=db.sites.find(x=>x.id===id)||{},required=new Set(['name','code','storekeeper','pm']);
 const fields=['name','code','address','storekeeper','storekeeperPhone','pm','pmPhone'].map(key=>'<div class="field '+(key==='name'||key==='address'?'span2':'')+'"><label for="passport-'+key+'">'+esc(passportLabels[key])+(required.has(key)?' *':'')+'</label><input id="passport-'+key+'" name="'+key+'" '+(required.has(key)?'required ':'')+'maxlength="'+(key==='address'?1000:key.endsWith('Phone')?80:120)+'" '+(key.endsWith('Phone')?'type="tel" ':'')+'value="'+attr(s[key]||'')+'"></div>').join('');
 openModal('<form id="site-form" data-id="'+attr(id||'')+'" data-version="'+(s.version||0)+'"><div class="form-grid">'+fields+'</div><div class="section-gap"><h3 class="small-heading">Дополнительные контакты</h3><div id="site-contact-editors">'+(s.contacts||[]).map(contactFields).join('')+'</div><button type="button" class="btn secondary" data-action="add-site-contact">'+icon('plus')+' Добавить контакт</button></div><div class="field section-gap"><label for="passport-comment">Комментарий по объекту</label><textarea id="passport-comment" name="comment" rows="4" maxlength="8000">'+esc(s.comment||'')+'</textarea></div><p class="tiny muted">Поля со звёздочкой обязательны. Сохранение не меняет исторические акты и связи объекта.</p></form>',s.id?'Изменить паспорт объекта':'Новый объект','Основные сведения и контакты',true,'<button class="btn secondary" data-action="close-modal">Отмена</button><button class="btn primary" data-action="save-site" data-id="'+attr(id||'')+'">Сохранить</button>');
};
function saveSitePassport(){
 const form=$('#site-form');if(!form||!form.reportValidity())return;
 for(const input of form.querySelectorAll('[required]'))if(!input.value.trim()){input.setCustomValidity('Заполните поле');input.reportValidity();input.setCustomValidity('');return}
 const id=form.dataset.id,version=Number(form.dataset.version),s=db.sites.find(x=>x.id===id);
 if(s&&s.version!==version)return toast('Паспорт изменён другим пользователем. Обновите данные и сравните изменения.',true);
 const fields=Object.fromEntries(new FormData(form));
 fields.contacts=[...form.querySelectorAll('.passport-contact-editor')].map(row=>Object.fromEntries([...row.querySelectorAll('[data-contact]')].map(input=>[input.dataset.contact,input.value.trim()])));
 if(db.sites.some(x=>x.id!==id&&x.name.toLocaleLowerCase()===fields.name.trim().toLocaleLowerCase()))return toast('Объект с таким названием уже существует',true);
 mutate(()=>{if(s)Object.assign(s,fields);else db.sites.push({id:uid(),...fields,isArchived:false});closeModal()},'Паспорт сохранён');
}
function archiveSite(id){
 if(!['manager','inspector'].includes(sessionUser?.role))return;
 const s=db.sites.find(x=>x.id===id);if(!s)return;
 const f=findSummary(id),visits=db.visits.filter(v=>v.siteId===id&&v.status==='planned').length;
 openModal('<p>'+esc(s.name)+'</p><p>'+(s.isArchived?'Объект снова будет доступен для новых выездов.':'Архивирование сохраняет все данные и не закрывает нарушения или выезды.')+'</p>'+(!s.isArchived&&(f.open||visits)?'<div class="notice" role="alert">Остаются открытые нарушения: '+f.open+'; незавершённые выезды: '+visits+'. Они продолжат отображаться в контроле.</div>':''),s.isArchived?'Вернуть объект в работу?':'Переместить объект в архив?','Подтвердите действие',false,'<button class="btn secondary" data-action="close-modal">Отмена</button><button class="btn primary" data-action="confirm-site-archive" data-id="'+attr(id)+'" data-version="'+s.version+'" data-archive="'+(!s.isArchived)+'">'+(s.isArchived?'Вернуть в работу':'В архив')+'</button>');
}
document.addEventListener('click',event=>{
 const button=event.target.closest('[data-action]');if(!button)return;const action=button.dataset.action;
 if(!['save-site','site-archive','confirm-site-archive','add-site-contact','remove-site-contact','site-history-more'].includes(action))return;
 event.preventDefault();event.stopImmediatePropagation();
 if(action==='site-history-more'){const s=db.sites.find(s=>s.id===ui.siteId);if(s)loadSiteHistory(s.id,s.version,button.dataset.before);return}
 if(!['manager','inspector'].includes(sessionUser?.role))return toast('Только просмотр',true);
 if(action==='save-site')return saveSitePassport();
 if(action==='site-archive')return archiveSite(button.dataset.id);
 if(action==='add-site-contact'){if(document.querySelectorAll('.passport-contact-editor').length>=100)return toast('Не более 100 контактов',true);$('#site-contact-editors').insertAdjacentHTML('beforeend',contactFields());return}
 if(action==='remove-site-contact'){button.closest('fieldset').remove();return}
 const s=db.sites.find(s=>s.id===button.dataset.id);
 if(!s||s.version!==Number(button.dataset.version))return toast('Объект изменён. Обновите данные.',true);
 mutate(()=>{s.isArchived=button.dataset.archive==='true';closeModal()},'Статус объекта сохранён');
},true);
document.addEventListener('input',event=>{
 if(event.target.id!=='site-search')return;const position=event.target.selectionStart;
 siteListState.query=event.target.value;render();$('#site-search')?.focus();$('#site-search')?.setSelectionRange(position,position);
});
document.addEventListener('change',event=>{
 if(event.target.id==='site-status-filter'){siteListState.status=event.target.value;render()}
});
