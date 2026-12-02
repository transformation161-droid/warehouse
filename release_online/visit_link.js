/* Issue45: explicit manager action; existing inspection and finding data stay untouched. */
(() => {
  'use strict';
  let busy=false, loading=false, active=null;
  const previousRender=render;
  render=function(){
    previousRender();
    if(sessionUser?.role!=='manager'||ui.page!=='schedule')return;
    document.querySelectorAll('[data-action="edit-visit"]').forEach(button=>{
      const visit=db.visits.find(v=>v.id===button.dataset.id);
      if(!visit||visit.status!=='planned')return;
      const link=document.createElement('button');link.type='button';link.className='btn secondary';
      link.dataset.action='link-existing-inspection';link.dataset.id=visit.id;
      link.textContent='Связать проведённую проверку';button.parentElement.append(link);
    });
  };
  function message(text){
    const target=document.querySelector('[data-visit-link-status]');
    if(target)target.textContent=text;
  }
  async function open(id){
    if(loading||busy)return;
    if(sessionUser?.role!=='manager')return;
    if(pending||sending)return toast('Сначала завершите неподтверждённую отправку.',true);
    loading=true;const owner=sessionUser.id;
    try{
      const data=await api('visits/'+encodeURIComponent(id)+'/inspection-candidates');
      if(sessionUser?.id!==owner||sessionUser.role!=='manager'||ui.modal||pending||sending)return;
      active={id,owner,data,body:null};
      const {visit,candidates,otherDates,reasons}=data;
      const rows=candidates.map(ins=>`<label class="card" style="display:block;margin:10px 0;padding:14px;overflow-wrap:anywhere"><input type="radio" name="inspectionId" value="${attr(ins.id)}" required> <strong>${fmtDate(ins.date)}</strong> · ${esc(ins.inspector)}<div class="tiny muted">Акт: ${esc(ins.id)}</div></label>`).join('');
      const different=otherDates.length?`<details class="section-gap"><summary>Акты с другой датой (${otherDates.length})</summary>${otherDates.map(ins=>`<p>${fmtDate(ins.date)} · ${esc(ins.inspector)} · ${esc(ins.id)}</p>`).join('')}<p class="muted">Дата плана исправляется отдельно через «Изменить». Дата акта сохраняется.</p></details>`:'';
      openModal(`<form id="visit-link-form"><p><strong>${esc(nameSite(visit.siteId))}</strong> · ${fmtDate(visit.date)} · ${esc(visit.assignee)}</p><p class="muted">Выберите существующий акт. Будет завершён только этот выезд; акт, его вопросы, фотографии и нарушения сохранятся.</p>${rows||`<div class="notice">${reasons.map(esc).join(' ')||'Подходящих актов нет.'}</div>`}${different}<p data-visit-link-status role="status" aria-live="polite"></p></form>`,
        'Связать проведённую проверку','Явная привязка без создания нового акта',false,
        `<button class="btn secondary" data-action="close-modal">Закрыть</button>${candidates.length?'<button class="btn primary" data-action="confirm-inspection-link">Связать выбранный акт</button>':''}`);
      const footer=document.querySelector('.modal-footer');if(footer)footer.style.flexWrap='wrap';
    }catch(error){toast(error.message,true)}
    finally{loading=false}
  }
  async function submit(){
    const a=active,form=document.querySelector('#visit-link-form');
    if(!a||!form||busy||sessionUser?.role!=='manager'||sessionUser.id!==a.owner)return;
    if(pending||sending)return message('Сначала завершите неподтверждённую отправку.');
    if(!a.body){
      if(!form.reportValidity())return;
      const selected=new FormData(form).get('inspectionId');
      const ins=a.data.candidates.find(i=>i.id===selected);if(!ins)return;
      if(!confirm('Связать выбранный акт с этим выездом? Данные акта и нарушений не изменятся.'))return;
      a.body={mutationId:crypto.randomUUID(),expectedVersion:a.data.visit.version,
              inspectionId:ins.id,expectedInspectionVersion:ins.version};
    }
    busy=true;form.querySelectorAll('input').forEach(x=>x.disabled=true);
    const button=document.querySelector('[data-action="confirm-inspection-link"]');if(button)button.disabled=true;
    message('Сохраняем связь…');
    try{
      const result=await api('visits/'+encodeURIComponent(a.id)+'/link-inspection',{method:'POST',body:JSON.stringify(a.body)});
      if(result.committed!==true||result.visitId!==a.id||result.inspectionId!==a.body.inspectionId)throw Error('Сервер не подтвердил связь. Повторите тот же запрос.');
      if(sessionUser?.id!==a.owner||sessionUser.role!=='manager')return;
      message('Выезд выполнен. Обновляем план…');
      db=await api('state');
      if(sessionUser?.id!==a.owner||sessionUser.role!=='manager')return;
      if(document.querySelector('#visit-link-form'))closeModal();
      active=null;render();toast('Проведённая проверка связана с выездом');
    }catch(error){
      if(sessionUser?.id!==a.owner)return;
      message(error.status===409?error.message+' Закройте окно и обновите план.':
        error.message+' Запрос сохранён в этом окне; повторите отправку для проверки результата.');
      if(button){button.disabled=error.status===409;button.textContent='Повторить отправку'}
    }finally{busy=false}
  }
  document.addEventListener('keydown',event=>{
    if(busy&&event.key==='Escape'&&document.querySelector('#visit-link-form')){
      event.preventDefault();event.stopImmediatePropagation();
    }
  },true);
  document.addEventListener('click',event=>{
    if(busy&&event.target.matches('[data-backdrop]')&&document.querySelector('#visit-link-form')){
      event.preventDefault();event.stopImmediatePropagation();return;
    }
    const button=event.target.closest('[data-action]');if(!button)return;
    if(button.dataset.action==='link-existing-inspection'){event.preventDefault();open(button.dataset.id)}
    if(button.dataset.action==='confirm-inspection-link'){event.preventDefault();submit()}
    if(busy&&button.dataset.action==='close-modal'&&document.querySelector('#visit-link-form')){
      event.preventDefault();event.stopImmediatePropagation();
    }
  },true);
  document.addEventListener('submit',event=>{
    if(event.target.id==='visit-link-form'){event.preventDefault();submit()}
  });
})();
