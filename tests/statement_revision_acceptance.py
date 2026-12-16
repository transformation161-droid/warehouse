"""Focused PR54 permissions/lifecycle and 1366/390 layout acceptance; synthetic only."""
import argparse,base64,json,os,secrets,threading,time
from pathlib import Path
from uuid import uuid4
from unittest.mock import patch
import psycopg,uvicorn
from psycopg.rows import dict_row
from fastapi.testclient import TestClient
from playwright.sync_api import sync_playwright,expect
from server.database import password_hash,now
from server.postgres_backend import Connection
from server.statement_policy import apply
from server.pg_admin import fingerprints
from server.statement_domain import digest,statement_key
from server.decision_versions import initial_document
from server.service import save_record
from tests.writeoff_environment import pilot
from tests.pg_environment import unused_port
from tests.test_writeoff_statements import line,source,workbook

def run(output):
 out=Path(output);out.mkdir(parents=True,exist_ok=True);checks=[];errors=[]
 def passed(name):
  checks.append(name);print('PASS: '+name,flush=True)
  (out/'report.json').write_text(json.dumps({'complete':False,'synthetic_only':True,'checks':checks,'errors':errors},indent=2))
 origin='http://127.0.0.1:'+str(unused_port())
 with pilot(origin) as (app,accounts,pg),patch.dict(os.environ,{'KSU_WRITEOFF_OWNER_ID':'manager','KSU_WRITEOFF_EDITOR_ID':'inspector'}):
  with psycopg.connect(pg['source']['admin']) as raw:
   before=fingerprints(raw,True);apply(raw,'manager','inspector');assert fingerprints(raw,True)==before
   con=Connection(raw)
   for ident,role in [('othermanager','manager'),('otherinspector','inspector')]:
    accounts[ident]={'id':ident,'username':ident,'name':'ДЕМО · Другой '+role,'role':role,'password':secrets.token_urlsafe(24)}
    a=accounts[ident];con.execute('insert into users values(?,?,?,?,?,1)',(a['id'],a['username'],a['name'],a['role'],password_hash(a['password'])))
  clients={}
  for ident,a in accounts.items():
   c=TestClient(app,base_url=origin,headers={'Origin':origin});c.__enter__()
   r=c.post('/api/login',json={'username':a['username'],'password':a['password']});assert r.status_code==200
   c.headers['X-CSRF-Token']=r.json()['csrf'];clients[ident]=c
  manager=clients['manager'];ksu=clients['inspector']
  def header(**kw):return {'siteId':'s1','date':'2031-04-03','document':'ДЕМО · Акт доступа','reportPeriod':'2031-Q2',**kw}
  def create(c,rows,h=None):
   r=c.post('/api/writeoff-statements',json={'operationId':uuid4().hex,'header':h or header(),'rows':rows});assert r.status_code==200,r.text;return r.json()['id']
  def detail(key,c=manager):
   r=c.get('/api/writeoff-statements/'+key,params={'limit':100});assert r.status_code==200,r.text;return r.json()
  def edit(c,key,row,**values):
   d=detail(key,c);r=c.post('/api/writeoff-statements/'+key,json={'operationId':uuid4().hex,'expectedRevision':d['revision'],'header':header(siteId=d['siteId'],date=d['date'],document=d['document'],reportPeriod=d['reportPeriods'][0]),'rows':[{'recordId':row,**values}]});assert r.status_code==200,r.text
  def wait(c,ident):
   for _ in range(600):
    j=c.get('/api/decision-imports/'+ident).json()
    if j['status'] not in ('inspecting','checking','committing'):return j
    time.sleep(.025)
   raise AssertionError('Import deadline')
  def upload(c,rows):
   r=c.post('/api/decision-imports',content=rows if isinstance(rows,bytes) else workbook(rows),headers={'X-KSU-Filename':'SYNTHETIC.xlsx'});assert r.status_code==200,r.text
   ident=r.json()['id'];wait(c,ident)
   r=c.post('/api/decision-imports/'+ident+'/preview',json={'reportPeriod':'2031-Q2','siteAliases':{'ДЕМО · Север':'s1','ДЕМО · Юг':'s2'},'aliasesConfirmed':True});assert r.status_code==200,r.text
   j=wait(c,ident);assert j['status']=='ready',j.get('message');return ident,j
  def deleted(op):return next(r for r in manager.get('/api/writeoff-statements/deleted').json()['rows'] if r['operation']==op)
  def remove(key,scope='statement',rid=None):
   d=detail(key);p={'operationId':uuid4().hex,'expectedRevision':d['revision'],'scope':scope}
   if rid:p['recordId']=rid
   r=manager.post('/api/writeoff-statements/'+key+'/remove',json=p);assert r.status_code==200,r.text
   return r.json()['operation'],p
  def restore(op):
   p={'operationId':uuid4().hex,'expectedRevision':deleted(op)['revision']}
   r=manager.post('/api/writeoff-statements/deleted/'+op+'/restore',json=p);assert r.status_code==200,r.text
   assert manager.post('/api/writeoff-statements/deleted/'+op+'/restore',json=p).json()['duplicate']
  try:
   assert ksu.get('/api/writeoff-statements/capabilities').json()=={'edit':True,'owner':False}
   assert clients['otherinspector'].get('/api/writeoff-statements/capabilities').json()['edit'] is False
   created=create(ksu,[line(toolType='ДЕМО · КСУ A'),line(toolType='ДЕМО · КСУ B')],header(siteId='s2',document='ДЕМО · Ввод КСУ'))
   d=detail(created);r0=d['rows'][0]
   # Confirm an Excel correction against a manually-created position; missing line stays.
   incoming=source(site='ДЕМО · Юг',document=d['document'],toolType=r0['toolType'],reimbursed='15')
   ident,j=upload(ksu,[incoming])
   if not j['statementPlan']['ready']:
    comp=ksu.get('/api/decision-imports/'+ident+'/statement-comparison').json()
    choices={str(r['row']):{'action':'replace','oldId':r0['id']} for r in comp['rows']}
    assert ksu.post('/api/decision-imports/'+ident+'/statement-compare',json={'choices':choices}).status_code==200
    j=wait(ksu,ident)
   r=ksu.post('/api/decision-imports/'+ident+'/statement-confirm',json={'token':j['statementPlan']['token']});assert r.status_code==200,r.text
   assert wait(ksu,ident)['status']=='done'
   assert detail(created)['totalRows']==2
   key=create(manager,[line(toolType='ДЕМО · Дрель A',cost='100',residual='50',reimbursed='10'),line(toolType='ДЕМО · Пила B',cost='200',residual='100',reimbursed='20'),line(toolType='ДЕМО · Рулетка C',cost='300',residual='150',reimbursed='30')])
   before=detail(key);old=next(r for r in before['rows'] if r['toolType']=='ДЕМО · Дрель A')
   edit(ksu,key,old['id'],reimbursed='5000')
   d=detail(key);assert d['metrics']['reimbursed']['value']=='5050',d['metrics']
   successor=next(r for r in d['rows'] if r['toolType']==old['toolType'])
   assert all(successor[f]==old[f] for f in ('sourceId','siteId','date','document'))
   history=ksu.get('/api/writeoff-statements/'+key+'/history').json()['rows']
   assert any(v['author_id']=='inspector' and v['summary'].get('changes') for v in history)
   passed('bound_ksu_create_excel_confirm_edit_other_author_preserve_absent_row_and_actual_audit_author')

   row=next(r for r in d['rows'] if r['toolType']=='ДЕМО · Пила B')
   original_file=workbook([source(sourceId=row['sourceId'],document=row['document'],date=row['date'],toolType=row['toolType'],cost='200',residual='100',reimbursed='20')])
   ident,j=upload(ksu,original_file)
   assert ksu.post('/api/decision-imports/'+ident+'/commit').status_code==200
   assert wait(ksu,ident)['status']=='done'
   rowop,p=remove(key,'row',row['id'])
   assert manager.post('/api/writeoff-statements/'+key+'/remove',json=p).json()['duplicate']
   assert detail(key)['metrics']['cost']['value']=='400'
   assert manager.post('/api/writeoff-statements/'+key+'/remove',json={**p,'operationId':uuid4().hex}).status_code==409
   # The exact prior file is a harmless duplicate after deletion, never a restore.
   ident,j=upload(ksu,original_file)
   assert not j['statementPlan']['ready'] and j['statementPlan']['counts'].get('deleted')==1,j['statementPlan']
   assert ksu.post('/api/decision-imports/'+ident+'/commit').status_code==200
   repeated=wait(ksu,ident);assert repeated['status']=='done' and repeated['duplicate']
   assert detail(key)['totalRows']==2
   # A changed file and forced commit must not revive the removed source identity.
   ident,j=upload(ksu,[source(sourceId=row['sourceId'],document=row['document'],date=row['date'],toolType=row['toolType'],cost='201',residual='100',reimbursed='20')])
   assert not j['statementPlan']['ready'] and j['statementPlan']['counts'].get('deleted')==1,j['statementPlan']
   assert ksu.post('/api/decision-imports/'+ident+'/commit').status_code==200
   assert wait(ksu,ident)['status']=='error'
   assert detail(key)['totalRows']==2
   # All three exclusive operations denied through API for each non-owner.
   for who in ('inspector','othermanager','viewer','otherinspector'):
    c=clients[who]
    for scope in ('row','statement'):
     q={'operationId':uuid4().hex,'expectedRevision':detail(key)['revision'],'scope':scope}
     if scope=='row':q['recordId']=detail(key)['rows'][0]['id']
     assert c.post('/api/writeoff-statements/'+key+'/remove',json=q).status_code==403,(who,scope)
    assert c.post('/api/writeoff-statements/deleted/'+rowop+'/restore',json={'operationId':uuid4().hex,'expectedRevision':deleted(rowop)['revision']}).status_code==403,who
   whole,_=remove(key);assert manager.get('/api/writeoff-statements/'+key).status_code==404
   restore(whole);assert detail(key)['totalRows']==2
   assert any(x['operation']==rowop for x in manager.get('/api/writeoff-statements/'+key+'/history').json()['deleted'])
   restore(rowop);assert detail(key)['totalRows']==3
   assert detail(key)['metrics']['cost']['value']=='600'
   passed('owner_row_statement_delete_restore_snapshot_no_double_totals_conflicts_replay_and_api_denials')

   # Shared old physical document: adjacent act must remain untouched.
   sig=digest('DEMO legacy shared');seen=set()
   with psycopg.connect(pg['source']['admin'],row_factory=dict_row) as raw:
    con=Connection(raw);con.execute('set local search_path=ksu,pg_catalog');con.execute("select set_config('ksu.actor','manager',true)")
    con.execute('insert into imports values(?,?,?,?)',(sig,'manager','{}',now()))
    for i,day in enumerate(('2031-02-01','2031-02-02'),1):
     value=source(sourceId='legacy-'+str(i),document='ДЕМО · Общий файл',date=day,siteId='s2',site='ДЕМО · Юг',reportPeriod='2031-Q1')
     rid=uuid4().hex;con.execute('insert into decision_records values(?,?,?,?,?,?,?,?)',(rid,sig,sig,'Ввод_списаний',i,'s2','manager',json.dumps(value,ensure_ascii=False)))
     doc,v=initial_document(con,sig,'s2',value,accounts['manager'],now(),seen)
     con.execute('insert into decision_entries values(?,?,?,?,?)',(rid,doc,v,'s2',None))
   a=statement_key('s2','2031-02-01','ДЕМО · Общий файл');b=statement_key('s2','2031-02-02','ДЕМО · Общий файл')
   saved=detail(b)
   op,_=remove(a);assert detail(b)['revision']==saved['revision'];restore(op)
   assert detail(b)['metrics']==saved['metrics']
   last=detail(a);assert manager.post('/api/writeoff-statements/'+a+'/remove',json={'operationId':uuid4().hex,'expectedRevision':last['revision'],'scope':'row','recordId':last['rows'][0]['id']}).status_code==409
   # No trusted owner means every account is refused, including manager.
   with psycopg.connect(pg['source']['admin']) as con:apply(con,'','inspector')
   with patch.dict(os.environ,{'KSU_WRITEOFF_OWNER_ID':''}):
    for who in ('manager','othermanager','inspector','viewer'):
     assert clients[who].post('/api/writeoff-statements/'+key+'/remove',json={'operationId':uuid4().hex,'expectedRevision':detail(key)['revision']}).status_code==403
     assert clients[who].post('/api/writeoff-statements/deleted/'+op+'/restore',json={'operationId':uuid4().hex,'expectedRevision':'a'*64}).status_code==403
   with psycopg.connect(pg['source']['admin']) as con:apply(con,'manager','inspector')
   with patch.dict(os.environ,{'KSU_WRITEOFF_OWNER_ID':'DEMO / invalid'}):
    assert manager.get('/api/writeoff-statements/capabilities').json()=={'edit':True,'owner':False}
    assert ksu.get('/api/writeoff-statements/capabilities').json()['edit']
    assert manager.post('/api/writeoff-statements/'+key+'/remove',json={'operationId':uuid4().hex,'expectedRevision':detail(key)['revision']}).status_code==403
   # Direct SQL cannot bypass owner policy or retire a row without a replacement.
   for who in ('inspector','othermanager','viewer'):
    denied=False
    try:
     with app.state.db.connect(accounts[who]) as con:
      r=detail(key)['rows'][0];v=con.execute('select * from decision_versions where document_id=? order by number desc limit 1',(r['documentId'],)).fetchone()
      signature=uuid4().hex;con.execute('insert into imports values(?,?,?,?)',(signature,who,'{}',now()))
      con.execute('insert into decision_versions values(?,?,?,?,?,?,?,?,?,?,?,?)',(uuid4().hex,r['documentId'],v['number']+1,v['id'],'s1',who,now(),'partial','ДЕМО · denied',signature,json.dumps({'kind':'statement-delete','items':[]}),uuid4().hex))
    except psycopg.Error:denied=True
    assert denied,who
   denied=False
   try:
    with app.state.db.connect(accounts['inspector']) as con:
     r=detail(key)['rows'][0];v=con.execute('select * from decision_versions where document_id=? order by number desc limit 1',(r['documentId'],)).fetchone()
     sig=uuid4().hex;vid=uuid4().hex;con.execute('insert into imports values(?,?,?,?)',(sig,'inspector','{}',now()))
     con.execute('insert into decision_versions values(?,?,?,?,?,?,?,?,?,?,?,?)',(vid,r['documentId'],v['number']+1,v['id'],'s1','inspector',now(),'partial','ДЕМО · unpaired',sig,json.dumps({'kind':'statement-edit','changes':[]}),vid))
     con.execute('insert into decision_retirements values(?,?,?)',(r['id'],vid,'s1'))
   except psycopg.Error:denied=True
   assert denied
   passed('shared_document_neighbour_last_row_fail_closed_bindings_and_direct_postgresql_guards')

   # Rich invented fixture for a single UI pass, never a corporate workbook.
   with psycopg.connect(pg['source']['admin'],row_factory=dict_row) as raw:
    con=Connection(raw);con.execute('set local search_path=ksu,pg_catalog');con.execute("select set_config('ksu.actor','manager',true)")
    r=con.execute("select data,version from records where collection='sites' and id='s1'").fetchone()
    data=json.loads(r['data']);data['name']='ДЕМО · Строительный участок «Северный корпус и инженерные сети учебного комплекса»'
    save_record(con,accounts['manager'],'sites','s1',data,r['version'])
   keys=[]
   for q in range(1,5):
    rows=[line(toolType='ДЕМО · '+name,quantity=str(i+1),cost='1234567.89',residual='765432.10',
       reimbursable='654321.09',reimbursed='543210.98',reason=['Недостача','Износ','Повреждение'][i%3],
       decision='ДЕМО · Решение\nhttps://bitrix.example.invalid/tasks/42',comment='ДЕМО · Первая строка\nВторая строка',responsible='ДЕМО · МОЛ') for i,name in enumerate(('Перфоратор','Генератор','Лазерный нивелир','Компрессор','Шуруповёрт','Пила'))]
    keys.append(create(manager,rows,header(date=f'2031-{q*3:02d}-15',document=f'ДЕМО · Наглядный акт {q}',reportPeriod=f'2031-Q{q}')))
   server=uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=int(origin.rsplit(':',1)[1]),access_log=False,log_level='error'))
   thread=threading.Thread(target=server.run,daemon=True);thread.start()
   for _ in range(100):
    if server.started:break
    time.sleep(.1)
   try:
    with sync_playwright() as pw:
     browser=pw.chromium.launch(headless=True);ctx=browser.new_context(viewport={'width':1366,'height':768})
     page=ctx.new_page();page.on('pageerror',lambda e:errors.append(e.stack or str(e)))
     def fit():
      dimensions=page.evaluate("()=>({width:innerWidth,document:document.documentElement.scrollWidth,wide:Array.from(document.querySelectorAll('body *')).map(e=>({tag:e.tagName,cls:String(e.className),right:e.getBoundingClientRect().right,width:e.getBoundingClientRect().width})).filter(e=>e.right>innerWidth+2&&e.width>2).slice(0,20)})")
      if dimensions['document']>dimensions['width']+1:
       page.screenshot(path=str(out/'layout-failure.png'),full_page=True)
       print('SYNTHETIC_SCREENSHOT layout-failure.png '+base64.b64encode((out/'layout-failure.png').read_bytes()).decode(),flush=True)
      assert dimensions['document']<=dimensions['width']+1,dimensions
      assert page.evaluate("()=>Array.from(document.querySelectorAll('.ws-register-totals strong,.ws-position-table td.ws-number')).filter(e=>e.getBoundingClientRect().width).every(e=>e.scrollWidth<=e.clientWidth+2)")
     page.goto(origin);page.locator('input[name=username]').fill('manager');page.locator('input[name=password]').fill(accounts['manager']['password']);page.locator('button[type=submit]').click()
     expect(page.locator('[data-ws-overview-year]')).to_be_visible(timeout=20000)
     page.locator('[data-ws-overview-year]').select_option('2031');expect(page.locator('.ws-paid')).to_contain_text('₽')
     expect(page.locator('.ws-overview-primary .stat-card')).to_have_count(3);expect(page.locator('.ws-overview-amount')).to_have_count(4)
     fit();page.screenshot(path=str(out/'01-overview.png'))
     page.locator('[data-ws-overview]').first.click();expect(page.locator('.ws-ledger-row')).not_to_have_count(0,timeout=20000)
     expect(page.locator('.ws-ledger-row').first.locator('[data-ws-total]')).to_have_count(5);fit();page.screenshot(path=str(out/'02-register.png'),full_page=True)
     page.locator('button[data-ws-open="'+keys[-1]+'"]').click();expect(page.locator('.ws-position-table')).to_be_visible()
     expect(page.locator('.ws-position-table thead th')).to_have_count(7);fit()
     page.locator('.ws-position-wrap [data-wo-action=toggle-row]').first.click();expect(page.locator('.ws-detail-row [data-ws-source-field]')).to_have_count(17)
     page.locator('.ws-position-wrap [data-wo-action=toggle-row]').first.click()
     page.locator('.ws-position-wrap .ws-menu summary').first.click();page.locator('.ws-position-wrap [data-wo-action=remove-row]').first.click()
     expect(page.locator('[data-wo-action=confirm-lifecycle]')).to_be_visible()
     page.locator('[data-wo-action=cancel-lifecycle]').click()
     assert detail(keys[-1])['totalRows']==6
     owner_menu=page.locator('.ws-position-wrap .ws-menu').first
     if owner_menu.get_attribute('open') is None:owner_menu.locator('summary').click()
     expect(owner_menu.locator('[data-wo-action=remove-row]')).to_be_visible()
     fit();page.screenshot(path=str(out/'03-statement-owner.png'),full_page=True)
     page.locator('[data-wo-action=back]').click();page.locator('[data-ws-tab=graphs]').click()
     expect(page.locator('[data-ws-chart]')).to_have_count(4,timeout=20000)
     expect(page.locator('[data-ws-period]')).to_have_count(16);expect(page.locator('.ws-sr-only')).to_have_count(4)
     assert page.locator('.ws-values').count()==0
     page.locator('[data-ws-values]').uncheck();expect(page.locator('.ws-svg-value')).to_have_count(0);expect(page.locator('.ws-sr-only')).to_have_count(4)
     page.locator('[data-ws-group=tools]').click();expect(page.locator('[data-ws-values]')).not_to_be_checked()
     first=page.locator('.ws-legend').inner_text();page.locator('[data-wo-action=series-page][data-ws-step="1"]').click()
     assert page.locator('.ws-legend').inner_text()!=first;expect(page.locator('[data-ws-period]')).to_have_count(16)
     page.locator('[data-wo-action=series-page][data-ws-step="-1"]').click()
     assert page.locator('.ws-legend').inner_text()==first
     page.locator('[data-ws-values]').check();fit();page.screenshot(path=str(out/'04-graphs.png'),full_page=True)
     page.locator('[data-ws-group=reasons]').click();expect(page.locator('[data-ws-chart]')).to_have_count(4);fit()
     page.set_viewport_size({'width':390,'height':844});page.wait_for_function("()=>document.querySelector('.sidebar').getBoundingClientRect().right<=1")
     page.wait_for_function("()=>{const charts=Array.from(document.querySelectorAll('[data-ws-chart] svg'));return charts.length===4&&charts.every(s=>s.viewBox.baseVal.width===340)}")
     assert page.evaluate("()=>Array.from(document.querySelectorAll('[data-ws-chart] svg')).every(s=>s.getBoundingClientRect().width/s.viewBox.baseVal.width>=.8)")
     fit();page.locator('[data-ws-tab=register]').click();expect(page.locator('.ws-ledger-row')).not_to_have_count(0);fit()
     page.locator('button[data-ws-open="'+keys[-1]+'"]').click();expect(page.locator('.ws-position-cards')).to_be_visible();fit()
     page.locator('.ws-position-cards article').first.locator('details').last.locator('summary').click()
     expect(page.locator('.ws-position-cards article').first.locator('[data-ws-source-field]')).to_have_count(17)
     # Same register and fixed object scope inside the passport.
     page.set_viewport_size({'width':1366,'height':768});page.locator('[data-nav=sites]').click();page.locator('[data-action=site-detail][data-id=s1]').first.click()
     expect(page.locator('#ws-register')).to_be_visible(timeout=20000);assert page.locator('[data-ws-filter=site]').count()==0
     page.locator('[data-wo-action=clear]').click();expect(page.locator('.ws-ledger-row')).not_to_have_count(0);fit()
     assert page.locator('.ws-reg-site').count()==0
     # Last remaining row uses one whole-statement confirmation and UI restore.
     page.locator('[data-nav=reports]').click()
     page.locator('[data-wo-action=back]').click()
     page.locator('button[data-ws-open="'+a+'"]').click()
     expect(page.locator('.ws-position-table')).to_be_visible()
     page.locator('.ws-position-wrap .ws-menu summary').first.click()
     page.locator('.ws-position-wrap [data-wo-action=remove-row]').first.click()
     expect(page.locator('.modal-backdrop')).to_have_count(1)
     expect(page.locator('[data-wo-action=confirm-lifecycle]')).to_have_text('Удалить ведомость')
     page.locator('[data-wo-action=confirm-lifecycle]').click()
     expect(page.locator('.modal-backdrop')).to_have_count(0,timeout=20000)
     page.locator('[data-ws-tab=deleted]').click()
     expect(page.locator('#ws-deleted')).to_be_visible()
     pending_op=next(r['operation'] for r in manager.get('/api/writeoff-statements/deleted').json()['rows'] if r['id']==a and r['scope']=='statement')
     page.locator('[data-wo-action=restore][data-ws-operation="'+pending_op+'"]').click()
     page.locator('[data-wo-action=confirm-lifecycle]').click()
     expect(page.locator('.modal-backdrop')).to_have_count(0,timeout=20000)
     assert detail(a)['totalRows']==1

     # The bound inspector gets the same financial editor without owner actions.
     page.locator('[data-action=logout]').click()
     page.locator('input[name=username]').fill('inspector')
     page.locator('input[name=password]').fill(accounts['inspector']['password'])
     page.locator('button[type=submit]').click()
     expect(page.locator('[data-nav=reports]')).to_be_visible(timeout=20000)
     page.locator('[data-nav=reports]').click()
     expect(page.locator('[data-wo-action=create]')).to_be_visible(timeout=20000)
     expect(page.locator('[data-ws-tab=deleted]')).to_have_count(0)
     page.locator('button[data-ws-open="'+keys[-1]+'"]').click()
     expect(page.locator('.ws-position-table')).to_be_visible()
     expect(page.locator('[data-wo-action=remove-row]')).to_have_count(0)
     expect(page.locator('[data-wo-action=remove-statement]')).to_have_count(0)
     active=detail(keys[-1],ksu)['rows'][0]
     page.locator('.ws-position-wrap [data-wo-action=edit][data-ws-id="'+active['id']+'"]').click()
     expect(page.locator('.modal-head h3')).to_have_text('Изменить строку')
     page.locator('[data-ws-field=reimbursed]').fill('543211,98')
     page.locator('[data-wo-action=save-editor]').click()
     expect(page.locator('#ws-editor')).to_have_count(0,timeout=20000)
     updated=next(r for r in detail(keys[-1],ksu)['rows'] if r['sourceId']==active['sourceId'])
     assert updated['reimbursed']=='543211.98' and updated['authorId']=='inspector'
     assert not errors,errors
     ctx.close();browser.close()
   finally:server.should_exit=True;thread.join(timeout=10)
   passed('owner_cancel_one_confirmation_1366_390_all_totals_details_series_paging_labels_and_object_scope')
  finally:
   for c in clients.values():c.__exit__(None,None,None)
 (out/'report.json').write_text(json.dumps({'complete':True,'synthetic_only':True,'production_accessed':False,'checks':checks,'errors':errors},indent=2))
 for name in ('01-overview.png','02-register.png','03-statement-owner.png','04-graphs.png'):
  print('SYNTHETIC_SCREENSHOT '+name+' '+base64.b64encode((out/name).read_bytes()).decode(),flush=True)
if __name__=='__main__':
 p=argparse.ArgumentParser();p.add_argument('--output',required=True);run(p.parse_args().output)
