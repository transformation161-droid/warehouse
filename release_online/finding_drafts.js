/* Private device drafts for NEW standalone findings. Checklist recovery is untouched. */
(()=>{
'use strict';
const DATABASE='ksu-finding-drafts-v1',FIELDS=['siteId','section','title','description','severity','status','owner','dueDate','resolution'];
let connection=null,active=null,opening=0;
const dirty=new Set();

const channel=typeof BroadcastChannel==='function'?new BroadcastChannel('ksu-finding-draft-account'):null;
const baseApi=api;
api=async function(path,...args){
 const result=await baseApi(path,...args);
 if(channel&&(path==='login'||path==='logout'))channel.postMessage({type:'account',owner:path==='login'?result.id:null});
 return result;
};
if(channel)channel.onmessage=event=>{
 if(event.data?.type==='account'&&sessionUser&&event.data.owner!==sessionUser.id){
  sessionUser=null;showLogin('Учётная запись изменена в другой вкладке. Ваши черновики сохранены.');
 }
};

function identity(){return sessionUser&&initialized&&sessionUser.role!=='viewer'?sessionUser.id:null}
function storage(){
 if(!connection)connection=new Promise((resolve,reject)=>{
  const r=indexedDB.open(DATABASE,1);
  r.onupgradeneeded=()=>{const s=r.result.createObjectStore('drafts',{keyPath:'key'});s.createIndex('owner','owner')};
  r.onerror=()=>{connection=null;reject(r.error)};
  r.onblocked=()=>{connection=null;reject(Error('Хранилище занято другой вкладкой'))};
  r.onsuccess=()=>{const d=r.result;d.onversionchange=()=>{d.close();connection=null};resolve(d)};
 });
 return connection;
}
async function records(owner){
 const d=await storage();
 return new Promise((resolve,reject)=>{
  const tx=d.transaction('drafts','readonly'),r=tx.objectStore('drafts').index('owner').getAll(owner);
  tx.oncomplete=()=>resolve((r.result||[]).filter(x=>x.owner===owner&&x.format===1).sort((a,b)=>b.updated-a.updated));
  tx.onabort=tx.onerror=()=>reject(tx.error||Error('Не удалось прочитать черновики'));
 });
}
async function update(doc,revision,remove=false){
 const d=await storage();
 return new Promise((resolve,reject)=>{
  let tx;try{tx=d.transaction('drafts','readwrite',{durability:'strict'})}catch{tx=d.transaction('drafts','readwrite')}
  const s=tx.objectStore('drafts'),get=s.get(doc.key);let failure;
  get.onsuccess=()=>{
   try{
    if((get.result?.revision||0)!==revision){const e=Error('Черновик изменён в другой вкладке. Ваш ввод остаётся в этой форме; не закрывайте её.');e.code='draft-conflict';throw e}
    if(remove)s.delete(doc.key);else s.put({...doc,revision:revision+1});
   }catch(e){failure=e;tx.abort()}
  };
  tx.oncomplete=()=>resolve(revision+1);
  tx.onabort=tx.onerror=()=>reject(failure||tx.error||Error('Не удалось записать черновик'));
 });
}
function status(st,message,error=false){
 if(active!==st||identity()!==st.doc.owner)return;
 const e=document.querySelector('[data-fd-status]');
 if(e){e.textContent=message;e.classList.toggle('negative',error)}
}
function capture(st){
 const form=document.querySelector('#finding-form');
 if(active!==st||!form||form.dataset.fdId!==st.doc.id||st.doc.request)return;
 for(const k of FIELDS)st.doc.fields[k]=form.elements[k]?.value||'';
}
function persist(st){
 const value=structuredClone(st.doc),writeSerial=st.writeSerial=(st.writeSerial||0)+1;value.updated=Date.now();dirty.add(st);
 status(st,'Сохраняем черновик…');
 const task=st.tail.then(async()=>{
  if(st.deleted)return;
  st.revision=await update(value,st.revision);
  st.saved=true;st.failed=false;
  st.completedWriteSerial=writeSerial;
  if(st.writeSerial===writeSerial){if(!st.photoWork)dirty.delete(st);status(st,st.photoWork?'Подготавливаем и сохраняем фото…':st.busy?'Сохраняем нарушение…':st.doc.request?'Отправка не подтверждена. Повторите тот же запрос; черновик сохранён.':'Черновик сохранён на этом устройстве')}
 });
 st.tail=task.catch(()=>{});
 return task.catch(e=>{st.failed=true;st.conflict=e.code==='draft-conflict';dirty.add(st);status(st,'Ошибка сохранения черновика. Не закрывайте страницу: '+e.message,true);throw e});
}
function changed(st){st.doc.sequence=++st.sequence;capture(st);return persist(st)}
function detached(st,save=true){
 capture(st);
 if(save&&st.touched&&!st.deleted)persist(st).catch(()=>{if(identity()===st.doc.owner)toast('Не удалось сохранить черновик на устройстве. Не закрывайте страницу.',true)});
 for(const url of st.urls)URL.revokeObjectURL(url);st.urls=[];
}
function paint(st){
 const form=document.querySelector('#finding-form');if(!form||active!==st)return;
 form.dataset.fdId=st.doc.id;
 for(const k of FIELDS){
  const input=form.elements[k];if(!input)continue;
  const value=st.doc.fields[k]||'';
  if(input.tagName==='SELECT'&&!Array.from(input.options).some(o=>o.value===value)){
   if(k==='siteId')continue;
   input.add(new Option(value,value));
  }
  input.value=value;
 }
 for(const k of ['description','resolution'])form.elements[k].maxLength=4000;
 form.elements.owner.maxLength=120;
 form.querySelectorAll('input,select,textarea').forEach(e=>e.disabled=!!st.doc.request||st.busy);
 let note=form.querySelector('[data-fd-status]');
 if(!note){note=document.createElement('p');note.dataset.fdStatus='';note.className='tiny muted';note.setAttribute('role','status');note.setAttribute('aria-live','polite');form.prepend(note)}
 note.textContent=st.feedback?st.feedback:st.failed?'Ошибка сохранения черновика. Не закрывайте страницу.':st.photoWork?'Подготавливаем и сохраняем фото…':st.busy?'Сохраняем нарушение…':dirty.has(st)?'Сохраняем черновик…':st.doc.request?'Отправка не подтверждена. Повторите тот же запрос; черновик сохранён.':st.saved?'Черновик сохранён на этом устройстве':'Черновик сохраняется только на этом устройстве';
 for(const url of st.urls)URL.revokeObjectURL(url);st.urls=[];
 for(const kind of ['photo','evidence']){
  const input=form.querySelector('[data-finding-upload="'+kind+'"]');if(!input)continue;
  let preview=form.querySelector('[data-fd-preview="'+kind+'"]');
  if(!preview){preview=document.createElement('div');preview.dataset.fdPreview=kind;input.after(preview)}
  preview.replaceChildren();
  const blob=st.doc.photos[kind];
  if(blob){
   const url=URL.createObjectURL(blob);st.urls.push(url);
   const img=document.createElement('img');img.src=url;img.alt=kind==='photo'?'Фото черновика нарушения':'Фото устранения в черновике';img.className='photo-preview';
   const button=document.createElement('button');button.type='button';button.className='btn secondary';button.dataset.fdRemovePhoto=kind;button.textContent='Убрать фото';button.disabled=!!st.doc.request||st.busy;
   preview.append(img,button);
  }
 }
 const save=document.querySelector('[data-action="save-finding"]');
 if(save){save.disabled=st.busy||st.photoWork>0;save.textContent=st.busy?'Сохраняем…':st.doc.request?'Повторить отправку':'Сохранить'}
 const footer=document.querySelector('.modal-footer');
 if(footer)footer.style.flexWrap='wrap';
 if(footer&&!footer.querySelector('[data-fd-delete]')){
  const button=document.createElement('button');button.type='button';button.className='btn secondary';button.dataset.fdDelete='';button.textContent='Удалить черновик';footer.prepend(button);
 }
}
const baseForm=findingForm,baseClose=closeModal,baseModal=renderModal,baseLogin=showLogin;
function openDocument(doc){
 if(identity()!==doc.owner)return;
 if(doc.fields.siteId&&!db.sites.some(s=>s.id===doc.fields.siteId))return toast('Объект черновика больше недоступен. Черновик сохранён; его можно удалить из списка.',true);
 if(active)detached(active);active=null;baseForm(null);
 const st={doc,revision:doc.revision||0,saved:!!doc.revision,tail:Promise.resolve(),sequence:doc.sequence||0,urls:[],busy:false,photoWork:0,touched:!!doc.revision,deleted:false};
 active=st;paint(st);
}
function fresh(){
 const owner=identity();if(!owner)return;
 const id=crypto.randomUUID();
 baseForm(null);const form=document.querySelector('#finding-form');
 const fields=Object.fromEntries(FIELDS.map(k=>[k,form.elements[k]?.value||'']));
 openDocument({format:1,key:owner+':'+id,owner,id,fields,photos:{},uploaded:{},request:null,updated:Date.now(),sequence:0});
}
async function choose(){
 const owner=identity(),token=++opening;if(!owner)return;
 try{
  const rows=await records(owner);
  if(identity()!==owner||token!==opening)return;
  if(!rows.length){fresh();return}
  const html='<p class="notice">Черновики хранятся только в этом браузере и ещё не являются зарегистрированными нарушениями. «Создать новое» сохраняет прежние черновики.</p>'+
   rows.map(d=>'<article class="card section-gap"><strong>'+esc(db.sites.some(s=>s.id===d.fields.siteId)?d.fields.title||'Без наименования':'Недоступный объект')+'</strong><p class="tiny muted">'+esc(new Date(d.updated).toLocaleString('ru-RU'))+'</p><button class="btn primary" data-fd-continue="'+attr(d.id)+'">Продолжить черновик</button> <button class="btn secondary" data-fd-delete-id="'+attr(d.id)+'">Удалить</button></article>').join('');
  openModal(html,'Черновики нарушений','Только ваша учётная запись',false,'<button class="btn secondary" data-action="close-modal">Закрыть</button><button class="btn primary" data-fd-new>Создать новое</button>');
 }catch(e){if(identity()===owner&&token===opening){fresh();if(active){active.failed=true;status(active,'Ошибка открытия хранилища. Черновик пока не сохраняется: '+e.message,true)}}}
}
findingForm=function(f){
 if(active){detached(active);active=null}
 if(f||!identity())return baseForm(f);
 return choose();
};
closeModal=function(){
 if(active?.busy)return toast('Дождитесь результата отправки. Черновик сохраняется.',true);
 if(active?.photoWork)return toast('Дождитесь подготовки и сохранения фото, затем закройте форму.',true);
 ++opening;
 const st=active;
 if(st?.conflict){
  if(!confirm('Черновик уже изменён в другой вкладке. Отказаться от несохранённых изменений только этой формы и закрыть её? Сохранённая версия другой вкладки останется.'))return;
  dirty.delete(st);detached(st,false);active=null;return baseClose();
 }
 if(st?.touched&&!st.deleted){
  capture(st);
  const closing=persist(st),closeSerial=st.writeSerial;
  closing.then(()=>{
   if(active===st&&st.writeSerial===closeSerial&&!st.busy&&!st.photoWork){detached(st,false);active=null;baseClose()}
  }).catch(()=>{});
  return;
 }
 if(st){detached(st,false);active=null}
 return baseClose();
};
renderModal=function(){
 const st=active;if(st)capture(st);
 baseModal();
 if(st&&document.querySelector('#finding-form'))paint(st);
 else if(st){detached(st);active=null}
};
showLogin=function(...args){
 ++opening;if(active){detached(active);active=null}
 return baseLogin(...args);
};
async function safeImage(file){
 if(!['image/jpeg','image/png','image/webp'].includes(file.type)||file.size>3000000)throw Error('Нужны JPEG, PNG или WEBP до 3 МБ');
 const image=await createImageBitmap(file);
 try{
  if(image.width*image.height>40000000)throw Error('Слишком большое разрешение фотографии');
  const scale=Math.min(1,1600/image.width,1600/image.height),canvas=document.createElement('canvas');
  canvas.width=Math.max(1,Math.round(image.width*scale));canvas.height=Math.max(1,Math.round(image.height*scale));
  canvas.getContext('2d').drawImage(image,0,0,canvas.width,canvas.height);
  return await new Promise((resolve,reject)=>canvas.toBlob(b=>b?resolve(b):reject(Error('Не удалось подготовить фото')),'image/jpeg',0.85));
 }finally{image.close()}
}
function base64(blob){return new Promise((resolve,reject)=>{const r=new FileReader();r.onload=()=>resolve(r.result.split(',')[1]);r.onerror=()=>reject(Error('Не удалось прочитать фото'));r.readAsDataURL(blob)})}
function owns(st){return active===st&&identity()===st.doc.owner}
async function submit(st){
 if(!owns(st)||st.busy||st.photoWork)return;
 if(pending||sending)return toast('Сначала завершите отправку предыдущих изменений',true);
 const form=document.querySelector('#finding-form');
 if(!st.doc.request){
  if(!form.reportValidity())return;
  capture(st);
  if(!st.doc.fields.title.trim())return toast('Укажите наименование',true);
  if(st.doc.fields.status==='closed'&&(!st.doc.fields.resolution.trim()||!st.doc.photos.evidence))return toast('Для закрытия нужны результат и фото-подтверждение',true);
 }
 st.feedback=null;st.busy=true;st.touched=true;sending=true;
 try{
  await changed(st);paint(st);
  if(!st.doc.request){
   const current=await api('state');
   if(!owns(st))throw Error('Учётная запись изменилась. Черновик сохранён.');
   if(!current.sites.some(s=>s.id===st.doc.fields.siteId))throw Error('Объект больше недоступен. Черновик сохранён.');
   const uploaded=st.doc.uploaded,site=st.doc.fields.siteId;
   if(uploaded.siteId!==site){st.doc.uploaded={siteId:site}}
   for(const kind of ['photo','evidence']){
    if(st.doc.photos[kind]&&!st.doc.uploaded[kind]){
     const content=await base64(st.doc.photos[kind]);
     if(!owns(st))throw Error('Учётная запись изменилась. Черновик сохранён.');
     const result=await api('media',{method:'POST',headers:{'X-KSU-Expected-User':st.doc.owner},body:JSON.stringify({siteId:site,content})});
     st.doc.uploaded[kind]=result.url;await changed(st);
    }
   }
   const data={...st.doc.fields,dueDate:st.doc.fields.dueDate||null,photo:st.doc.uploaded.photo||'',evidence:st.doc.uploaded.evidence||'',inspectionId:null,questionId:null,closedAt:st.doc.fields.status==='closed'?today():null,repeat:false};
   st.doc.request={mutationId:crypto.randomUUID(),changes:[{collection:'findings',id:st.doc.id,expectedVersion:0,data}]};
   await changed(st);paint(st);
  }
  if(!owns(st))throw Error('Учётная запись изменилась. Черновик сохранён.');
  const result=await api('changes',{method:'POST',headers:{'X-KSU-Expected-User':st.doc.owner},body:JSON.stringify(st.doc.request)});
  if(!Array.isArray(result?.findings)||!result.findings.some(f=>f.id===st.doc.id))throw Error('Сервер не подтвердил создание нарушения. Черновик сохранён.');
  // Only an acknowledged successful mutation authorizes local deletion.
  try{await st.tail;await update(st.doc,st.revision,true);st.deleted=true;dirty.delete(st)}
  catch(e){status(st,'Нарушение сохранено на сервере. Ошибка очистки черновика: '+e.message,true);throw Error('Нарушение уже сохранено. Локальная копия остаётся; повтор безопасен.')}
  if(owns(st)){db=result;connected=true;st.busy=false;detached(st);active=null;baseClose();render();toast('Нарушение сохранено в общей базе')}
 }catch(e){
  if(e.status===422&&st.doc.request){st.doc.request=null;await changed(st).catch(()=>{})}
  if(owns(st)){st.feedback=(st.doc.request?'Отправка не подтверждена. Повторите тот же запрос. ':'Нарушение не сохранено на сервере. ')+e.message;paint(st);status(st,st.feedback,true)}
 }finally{st.busy=false;sending=false;if(owns(st))paint(st)}
}
document.addEventListener('submit',e=>{if(active&&e.target.id==='finding-form')e.preventDefault()},true);
document.addEventListener('input',e=>{
 const st=active;if(!st||!e.target.closest('#finding-form')||e.target.type==='file'||st.doc.request||st.busy)return;
 st.feedback=null;st.touched=true;changed(st).catch(()=>{});
});
document.addEventListener('change',e=>{
 const st=active;if(!st||!e.target.closest('#finding-form'))return;
 const kind=e.target.dataset.findingUpload;
 if(!kind){if(!st.doc.request&&!st.busy){st.touched=true;changed(st).catch(()=>{})}return}
 // Capture phase prevents the legacy eager server upload ONLY for new drafts.
 e.stopImmediatePropagation();const file=e.target.files[0];if(!file||st.busy||st.doc.request)return;
 st.touched=true;capture(st);st.photoWork++;dirty.add(st);status(st,'Подготавливаем и сохраняем фото…');
 const generation=st.photoGeneration||(st.photoGeneration={});const token=(generation[kind]||0)+1;generation[kind]=token;
 safeImage(file).then(async blob=>{
  if(st.deleted||generation[kind]!==token)return;
  st.feedback=null;st.doc.photos[kind]=blob;delete st.doc.uploaded[kind];await changed(st);
 }).catch(err=>{st.feedback='Ошибка сохранения фото: '+err.message;st.failed=true;dirty.add(st);status(st,st.feedback,true)}).finally(()=>{st.photoWork--;if(!st.photoWork&&!st.failed&&st.completedWriteSerial===st.writeSerial)dirty.delete(st);if(owns(st))paint(st)});
},true);
document.addEventListener('click',async e=>{
 const button=e.target.closest('button');if(!button)return;
 const st=active;
 if(st&&button.dataset.action==='save-finding'){
  e.preventDefault();e.stopImmediatePropagation();await submit(st);return;
 }
 if(button.hasAttribute('data-fd-new')){e.stopImmediatePropagation();++opening;fresh();return}
 if(button.hasAttribute('data-fd-continue')){
  e.stopImmediatePropagation();const owner=identity();if(!owner)return;
  try{const rows=await records(owner);if(identity()===owner){const doc=rows.find(d=>d.id===button.dataset.fdContinue);if(doc)openDocument(doc)}}catch(err){toast(err.message,true)}return;
 }
 if(st&&button.dataset.fdRemovePhoto){
  e.stopImmediatePropagation();if(st.busy||st.doc.request)return;
  delete st.doc.photos[button.dataset.fdRemovePhoto];delete st.doc.uploaded[button.dataset.fdRemovePhoto];
  st.touched=true;changed(st).then(()=>paint(st)).catch(()=>{});return;
 }
 if(button.hasAttribute('data-fd-delete')||button.hasAttribute('data-fd-delete-id')){
  e.stopImmediatePropagation();if(st?.busy)return;
  if(!confirm('Удалить этот локальный черновик и фотографии? Если запрос уже отправлялся, нарушение могло сохраниться на сервере; его эта команда не удаляет.'))return;
  const owner=identity();if(!owner)return;
  try{
   if(st){await st.tail;await update(st.doc,st.revision,true);st.deleted=true;dirty.delete(st);detached(st);active=null;baseClose()}
   else {const doc=(await records(owner)).find(d=>d.id===button.dataset.fdDeleteId);if(doc)await update(doc,doc.revision,true);if(identity()===owner)await choose()}
  }catch(err){toast('Черновик не удалён: '+err.message,true)}return;
 }
},true);
window.addEventListener('pagehide',()=>{if(active?.touched){capture(active);persist(active).catch(()=>{})}});
window.addEventListener('beforeunload',e=>{if(active?.photoWork||dirty.size){e.preventDefault();e.returnValue=''}});
})();
