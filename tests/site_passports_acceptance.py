"""Release2: exact previous SQL -> new policies, real PG17 API/RLS, browser and restore."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import base64
import io
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch
from uuid import uuid4

import psycopg
import uvicorn
from fastapi.testclient import TestClient
from PIL import Image,ImageOps,ImageDraw
from playwright.sync_api import sync_playwright,expect
from deploy.release_candidate.bundle import export,verify
from server.app import create_app
from server.pg_admin import fingerprints
from server.pg_backup import backup_database,restore_database
from server.site_passports import change_policies
from tests.managed_pg_environment import environment
from tests.pg_environment import IMAGE,unused_port
from tests.pg_tools import prepare

BASE='487574e6e0c547dad915401d9e7779bbe799a372'
PRODUCTION='1f484d0a89d93d71f02134008dada42f7197207f'


def run(output):
    out=Path(output);out.mkdir(parents=True,exist_ok=True)
    checks={};errors=[]
    def passed(name):
        checks[name]=True;print('PASS: '+name,flush=True)
        (out/'report.json').write_text(json.dumps({'complete':False,'synthetic_only':True,'checks':checks,'browser_errors':errors,'production_touched':False},ensure_ascii=False,indent=2))
    with tempfile.TemporaryDirectory(prefix='release2-synthetic-') as folder,environment() as pg:
        root=Path(folder);previous=root/'previous';export(BASE,previous,'postgresql');assert verify(previous)==BASE
        production=root/'production';export(PRODUCTION,production,'postgresql')
        accounts={role:secrets.token_urlsafe(24) for role in ('manager','inspector','viewer')}
        old_code="""
import json,sys,os
from server.pg_admin import initialize
from server.database import password_hash
from server.postgres_backend import Connection
from server.service import save_record
from server.checklist_template import QUESTIONS
from server.offline import current_checklist
from server.database import ROOT
v=json.load(sys.stdin);initialize(v['dsn'],'ksu_runtime','ksu_backup')
import psycopg
from psycopg.rows import dict_row
with psycopg.connect(v['dsn'],row_factory=dict_row) as raw:
 con=Connection(raw);con.execute('set local search_path=ksu,pg_catalog')
 for role,password in v['accounts'].items():con.execute('insert into users values(?,?,?,?,?,1)',(role,role,'DEMO '+role,role,password_hash(password)))
 con.execute("insert into user_sites values('viewer','s1')")
 con.execute("select set_config('ksu.actor','manager',true)")
 for ident,name in [('s1','DEMO North'),('s2','DEMO South')]:save_record(con,{'id':'manager','role':'manager'},'sites',ident,{'name':name,'code':ident},0)
 for q in QUESTIONS:save_record(con,{'id':'manager','role':'manager'},'questions',q['id'],{k:v for k,v in q.items() if k!='id'},0)
 current_checklist(con)
 raw.execute((ROOT/'server/postgres/005_inventory_count.sql').read_text())
"""
        initial=subprocess.run([sys.executable,'-c',old_code],cwd=root,env={**os.environ,'PYTHONPATH':str(previous)},
            input=json.dumps({'dsn':pg['source']['admin'],'accounts':accounts}),text=True,capture_output=True,timeout=60)
        assert initial.returncode==0,'Exact accepted-base initialization failed: '+initial.stderr[-2000:]
        def facts(kind='source'):
            with psycopg.connect(pg[kind]['admin']) as con:
                con.execute('set transaction isolation level repeatable read read only')
                return fingerprints(con,True)
        before=facts();result=change_policies(pg['source']['admin'])
        assert result['tables']==before and result['business_tables_verified']==16
        passed('exact_pr51_pg4_inventory_policy_upgrade_preserves_all_16_tables')
        port=unused_port();origin=f'http://127.0.0.1:{port}'
        values={'KSU_DATABASE_URL':pg['source']['runtime'],'KSU_WORK_DIR':str(root/'work'),
                'KSU_PG_TRANSPORT_PROFILE':'verify-full','KSU_OFFLINE_MODE':'pilot','KSU_OFFLINE_USER_IDS':'inspector',
                'KSU_OFFLINE_DEPLOYMENT_ID':'e'*32,'KSU_VIEWER_ACCESS':'enabled','KSU_SCHEMA_MODE':'verified',
                'KSU_DEPLOYMENT_PROFILE':'production','KSU_WRITEOFF_ANALYTICS_ENABLED':'on','KSU_INVENTORY_PLAN_ENABLED':'on'}
        with patch.dict(os.environ,values):
            app=create_app('postgresql',origin,False)
            clients={}
            def login(role):
                c=TestClient(app,base_url=origin,headers={'Origin':origin})
                r=c.post('/api/login',json={'username':role,'password':accounts[role]});assert r.status_code==200,r.text
                c.headers['X-CSRF-Token']=r.json()['csrf'];return c
            def state(role='manager'):return clients[role].get('/api/state').json()
            def change(role,collection,data,ident=None,version=0,body=None):
                return clients[role].post('/api/changes',json=body or {'mutationId':uuid4().hex,'changes':[
                    {'collection':collection,'id':ident or uuid4().hex,'expectedVersion':version,'data':data}]})
            def site(ident):return next(s for s in state()['sites'] if s['id']==ident)
            def fields(s,**extra):return {k:v for k,v in s.items() if k not in ('id','version','createdBy','createdAt','updatedAt')}|extra
            def required(**extra):return {'name':'ДЕМО · Объект '+uuid4().hex[:6],'code':'DEMO-NEW','storekeeper':'ДЕМО · Анна Кладовщик','pm':'ДЕМО · Иван РП',**extra}
            try:
                clients={role:login(role) for role in accounts}
                assert len(state('inspector')['sites'])==2 and len(state('viewer')['sites'])==1
                for role in ('manager','inspector'):
                    r=change(role,'sites',required(),'by-'+role);assert r.status_code==200,r.text
                assert len(state('inspector')['sites'])==4
                with psycopg.connect(pg['source']['admin']) as con:
                    assert con.execute("select count(*) from ksu.user_sites where user_id='inspector'").fetchone()[0]==0
                passed('both_roles_create_and_inspector_all_old_new_sites_without_user_sites')
                for k in ('name','code','storekeeper','pm'):
                    r=change('inspector','sites',required(**{k:'  '}));assert r.status_code==422,(k,r.text)
                assert change('inspector','sites',{'isArchived':True},'s2',1).status_code==200
                assert change('manager','sites',{'isArchived':False},'s2',2).status_code==200
                assert change('inspector','sites',{'name':'Incomplete legacy edit'},'s2',3).status_code==422
                passed('mandatory_fields_and_legacy_archive_without_backfill')
                passport=required(name='ДЕМО · Северный квартал',code='NS-01',address='ДЕМО · Строительная улица, 12',
                    storekeeperPhone='+7 (000) 111-22-33',pmPhone='+7 (000) 222-33-44',
                    contacts=[{'position':'Прораб','name':'ДЕМО · Олег Первый','phone':'+7 000 333','note':'Въезд со двора'},
                              {'position':'Прораб','name':'ДЕМО · Елена Вторая','phone':'+7 000 444','note':'Склад №2'}],
                    comment='ДЕМО · Склад в северном корпусе.\nДоступ по предварительному звонку.')
                assert change('inspector','sites',passport,'s1',1).status_code==200
                p=site('s1');passport['contacts'][0]['note']='Обновлённое примечание'
                assert change('manager','sites',passport,'s1',p['version']).status_code==200
                history=clients['inspector'].get('/api/history?collection=sites&record_id=s1')
                assert history.status_code==200 and len(history.json())==3,history.text
                assert history.json()[0]['before']['contacts'][0]['note']=='Въезд со двора'
                assert 'storekeeper' not in state('viewer')['sites'][0]
                assert clients['viewer'].get('/api/history?collection=sites&record_id=s1').status_code==403
                passed('cross_author_full_passport_contacts_audit_and_viewer_privacy')
                p=site('s1')
                with ThreadPoolExecutor(2) as pool:
                    results=list(pool.map(lambda role:change(role,'sites',fields(p,comment='ДЕМО · '+role),'s1',p['version']).status_code,('manager','inspector')))
                assert sorted(results)==[200,409],results
                p=site('s1')
                assert change('manager','sites',fields(p,comment=passport['comment']),'s1',p['version']).status_code==200
                passed('concurrent_manager_inspector_edit_has_one_winner')
                picture=io.BytesIO();Image.new('RGB',(80,60),'#123456').save(picture,format='PNG')
                media=clients['inspector'].post('/api/media',json={'siteId':'s2','content':base64.b64encode(picture.getvalue()).decode()})
                assert media.status_code==200,media.text
                finding=change('inspector','findings',{'siteId':'s2','title':'ДЕМО · Нарушение без назначения','photo':media.json()['url']},'finding')
                assert finding.status_code==200,finding.text
                assert clients['inspector'].get(media.json()['url']).status_code==200
                assert clients['viewer'].get(media.json()['url']).status_code==404
                for ext in ('pdf','xlsx'):
                    report=clients['inspector'].get('/api/reports/'+ext+'?site=s2')
                    assert report.status_code==200 and len(report.content)>100,report.text[:100]
                passed('unassigned_site_findings_photos_reports_and_independent_viewer_attachment_acl')
                # A manager's imported plan on a site with no inspector assignment.
                raw_plan=b"item;externalId;price\nDEMO drill;tool-1;100\nDEMO saw;tool-2;200\n"
                plan=clients['manager'].post('/api/inventory-plan/commit',json={'name':'DEMO.csv',
                    'content':base64.b64encode(raw_plan).decode(),'siteId':'s2','date':'2026-12-03','title':'ДЕМО · Рабочий пересчёт'})
                assert plan.status_code==200,plan.text
                inventory_id=plan.json()['inventoryId']
                lines=[line for line in state('inspector')['inventoryLines'] if line['inventoryId']==inventory_id]
                assert len(lines)==2
                for index,line in enumerate(lines):
                    counted=clients['inspector'].patch('/api/inventory-lines/'+line['id']+'/count',json={
                        'expectedVersion':line['version'],'actual':1+index,'reason':'ДЕМО · Излишек' if index else ''})
                    assert counted.status_code==200,counted.text
                inv=next(i for i in state()['inventories'] if i['id']==inventory_id)
                assert clients['inspector'].post('/api/inventories/'+inventory_id+'/finalize',json={'expectedVersion':inv['version']}).status_code==403
                assert clients['manager'].post('/api/inventories/'+inventory_id+'/finalize',json={'expectedVersion':inv['version']}).status_code==200
                saved_inventory={k:state()[k] for k in ('inventories','inventoryLines')}
                assert clients['inspector'].get('/api/writeoff-analytics?site=s2').status_code==200
                passed('unassigned_site_cross_author_inventory_counting_preserves_manager_approval_and_analytics')
                visit={'siteId':'s1','date':'2026-12-03','assignedTo':'inspector'}
                assert change('manager','visits',visit,'planned').status_code==200
                package=clients['inspector'].post('/api/offline/packages',json={'siteIds':['s1','s2']})
                assert package.status_code==200,package.text
                pending={'mutationId':uuid4().hex,'packageId':package.json()['id'],'changes':[{'collection':'findings','id':'offline-old-site',
                    'expectedVersion':0,'data':{'siteId':'s2','title':'ДЕМО · Из ранее выданного пакета'}}]}
                p=site('s2')
                assert change('manager','sites',required(name='ДЕМО · Юг после переименования',code='S-02'),'s2',p['version']).status_code==200
                p=site('s2');assert change('inspector','sites',{'isArchived':True},'s2',p['version']).status_code==200
                sent=clients['inspector'].post('/api/offline/changes',json=pending);assert sent.status_code==200,sent.text
                assert clients['inspector'].post('/api/offline/changes',json=pending).json()==sent.json()
                assert sum(f['id']=='offline-old-site' for f in state()['findings'])==1
                assert all(state()[k]==v for k,v in saved_inventory.items())
                passed('old_offline_package_pending_mutation_and_receipt_survive_rename_archive')
                p=site('s1');before_related={k:state()[k] for k in ('findings','inspections','visits','inventories','inventoryLines')}
                assert change('inspector','sites',{'isArchived':True},'s1',p['version']).status_code==200
                assert all(state()[k]==v for k,v in before_related.items())
                assert change('manager','visits',visit,'new-archived').status_code==409
                questions=state('inspector')['questions'];act={'collection':'inspections','id':'act','expectedVersion':0,'data':{
                    'siteId':'s1','date':'2026-12-03','inspector':'DEMO','results':[{'questionId':q['id'],'status':'ok'} for q in questions]}}
                completed=change('inspector','visits',{},body={'mutationId':uuid4().hex,'changes':[act,{'collection':'visits','id':'planned','expectedVersion':1,'data':{**visit,'status':'completed','inspectionId':'act'}}]})
                assert completed.status_code==200,completed.text
                p=site('s1');assert change('manager','sites',{'isArchived':False},'s1',p['version']).status_code==200
                passed('archive_keeps_all_history_and_old_planned_visit_can_complete')
                # A pending visit and finding exercise the archive warning and priority controls.
                assert change('manager','visits',visit,'warning-visit').status_code==200
                assert change('inspector','findings',{'siteId':'s1','title':'ДЕМО · Требуется контроль'},'warning-finding').status_code==200
                for role in ('inspector','viewer'):
                    assert clients[role].post('/api/users',json={'role':'manager'}).status_code!=200
                    assert clients[role].delete('/api/sites/s1').status_code!=200
                for data in (passport,{'isArchived':True}):
                    assert change('viewer','sites',data,'s1',site('s1')['version']).status_code==403
                assert change('inspector','questions',{'section':'DEMO','title':'Escalation'}).status_code==403
                passed('viewer_and_inspector_administrative_and_physical_delete_denials')
                # Direct SQL uses the real non-owner runtime role, not an administrator.
                with psycopg.connect(pg['source']['runtime']) as raw:
                    raw.execute("set local search_path=ksu,pg_catalog");raw.execute("select set_config('ksu.actor','inspector',true)")
                    assert raw.execute("select count(*) from records where collection='sites'").fetchone()[0]==4
                    assert raw.execute("select accessible('s2')").fetchone()[0] is True
                def denied(query):
                    try:
                        with psycopg.connect(pg['source']['runtime']) as raw:
                            raw.execute("set local search_path=ksu,pg_catalog");raw.execute("select set_config('ksu.actor','inspector',true)");result=raw.execute(query)
                            if result.rowcount==0:return
                    except psycopg.Error:return
                    raise AssertionError('SQL unexpectedly allowed: '+query)
                for query in ("update users set role='manager' where id='inspector'","insert into user_sites values('viewer','s2')",
                    "delete from records where collection='sites' and id='s2'","set role ksu_admin",
                    "update records set data='{}',version=version+1 where collection='sites' and id='s1'",
                    "update records set data='{}',version=version+1 where collection='questions'"):
                    denied(query)
                passed('actual_runtime_pg_rls_trigger_user_role_access_and_delete_guards')
                # Browser uses the actual app and HTTP, with no route mocking.
                server=uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=port,log_level='error',access_log=False))
                thread=threading.Thread(target=server.run,daemon=True);thread.start()
                for _ in range(100):
                    if server.started:break
                    time.sleep(.1)
                else:raise AssertionError('HTTP app did not start')
                try:
                    with sync_playwright() as pw:
                        browser=pw.chromium.launch(headless=True)
                        page=browser.new_page(viewport={'width':1440,'height':1050});page.on('pageerror',lambda e:errors.append(str(e)))
                        def browser_login(role,target=page):
                            target.goto(origin);target.locator('#username').fill(role);target.locator('#password').fill(accounts[role]);target.locator('#login-form button').click();expect(target.locator('.workspace')).to_be_visible()
                        def shot(name,target=page):
                            dest=str(out/(name+'.png'))
                            if target.locator('.modal').count():target.locator('.modal').screenshot(path=dest)
                            elif name=='09-mobile-passport':target.screenshot(path=dest,full_page=True)  # Atomic page capture survives background refresh.
                            else:target.screenshot(path=dest)
                        browser_login('manager')
                        clean=site('by-manager');assert change('manager','sites',{'isArchived':True},clean['id'],clean['version']).status_code==200
                        page.reload();expect(page.locator('.stat-card').first.locator('.stat-value')).to_have_text('2')
                        expect(page.locator('.object-row [data-action=site-detail][data-id=by-manager]')).to_have_count(0)
                        expect(page.locator('.object-row [data-action=site-detail][data-id=s2]')).to_have_count(1)
                        clean=site('by-manager');assert change('manager','sites',{'isArchived':False},clean['id'],clean['version']).status_code==200
                        page.reload();expect(page.locator('.workspace')).to_be_visible();page.evaluate("navTo('sites')")
                        passed('dashboard_active_count_and_archived_priority_with_and_without_open_problems')
                        expect(page.locator('.object-card')).to_have_count(4);shot('01-sites')
                        page.locator('#site-status-filter').select_option('archived');expect(page.locator('.object-card')).to_have_count(1);shot('02-archive')
                        page.locator('#site-status-filter').select_option('all')
                        page.locator('#site-search').fill('Анна');expect(page.locator('.object-card')).to_have_count(4)
                        page.locator('#site-search').fill('NS-01');expect(page.locator('.object-card')).to_have_count(1)
                        page.locator('[data-action=site-detail]').click();expect(page.locator('#site-history-content')).to_contain_text('Изменение паспорта')
                        expect(page.locator('.site-passport a[href^="tel:"]')).to_have_count(4)
                        assert page.evaluate("document.querySelector('.site-passport').getBoundingClientRect().top < document.querySelector('.wo-site-visuals').getBoundingClientRect().top")
                        expect(page.locator('section').filter(has=page.locator('.card-title',has_text='История инвентаризаций'))).to_have_count(1)
                        assert page.evaluate("document.querySelector('#site-passport-history').getBoundingClientRect().top > document.querySelector('.wo-site-visuals').getBoundingClientRect().top")
                        shot('03-passport')
                        page.locator('.site-passport').screenshot(path=str(out/'11-passport-contacts.png'))
                        history_count=len(clients['manager'].get('/api/history?collection=sites&record_id=s1').json())
                        expect(page.locator('#site-history-content .passport-history-entry')).to_have_count(history_count)
                        page.evaluate('render()')
                        expect(page.locator('#site-history-content .passport-history-entry')).to_have_count(history_count)
                        expect(page.locator('#site-history-content')).not_to_contain_text('Загрузка')
                        page.locator('#site-passport-history').screenshot(path=str(out/'06-history.png'))
                        page.locator('[data-action=edit-site]').click();expect(page.locator('.passport-contact-editor')).to_have_count(2);shot('04-edit-contacts')
                        page.locator('[data-action=add-site-contact]').click()
                        last=page.locator('.passport-contact-editor').last;last.locator('[data-contact=name]').fill('ДЕМО · Третий')
                        last.locator('[data-contact=position]').fill('Прораб')
                        page.locator('[data-action=save-site]').click();expect(page.locator('#sync-status')).to_have_text('Общая база · синхронизировано')
                        expect(page.locator('.passport-contact')).to_have_count(3)
                        page.locator('[data-action=edit-site]').click();page.locator('.passport-contact-editor').last.locator('[data-action=remove-site-contact]').click()
                        page.locator('[data-action=save-site]').click();expect(page.locator('.passport-contact')).to_have_count(2)
                        page.locator('[data-action=site-archive]').click();expect(page.locator('.modal')).to_contain_text('Остаются открытые нарушения');shot('07-archive-warning')
                        page.locator('[data-action=confirm-site-archive]').evaluate("(button)=>{button.click();button.click()}");expect(page.locator('#sync-status')).to_have_text('Общая база · синхронизировано')
                        expect(page.locator('.site-passport')).to_contain_text('В архиве')
                        page.reload();expect(page.locator('.workspace')).to_be_visible();page.evaluate("navTo('sites','s1')")
                        expect(page.locator('.site-passport')).to_contain_text('Северный квартал')
                        page.locator('[data-action=logout]').click();browser_login('inspector');page.evaluate("navTo('sites')")
                        expect(page.locator('.object-card')).to_have_count(4);expect(page.locator('[data-action=add-site]')).to_be_visible();shot('08-inspector')
                        page.locator('[data-action=add-site]').click();expect(page.locator('#site-form [required]')).to_have_count(4);shot('05-create')
                        page.locator('[data-action=save-site]').click();expect(page.locator('#site-form')).to_be_visible()
                        page.locator('[data-action=close-modal]').last.click()
                        mobile=browser.new_context(**pw.devices['Pixel 7']);phone=mobile.new_page();phone.on('pageerror',lambda e:errors.append(str(e)))
                        browser_login('inspector',phone);phone.evaluate("navTo('sites','s1')")
                        expect(phone.locator('.site-passport')).to_contain_text('В архиве')
                        assert phone.evaluate('document.documentElement.scrollWidth <= innerWidth+1')
                        shot('09-mobile-passport',phone)
                        phone.locator('[data-action=edit-site]').click();expect(phone.locator('#site-form')).to_be_visible();shot('10-mobile-edit',phone)
                        assert phone.evaluate('document.documentElement.scrollWidth <= innerWidth+1')
                        mobile.close();browser.close()
                    assert not errors,errors
                    passed('real_desktop_android_viewports_search_filters_contacts_history_archive_warning_persistence')
                finally:server.should_exit=True;thread.join(timeout=10)
                # Independent PG cluster, exact table fingerprints, fresh app accounts and metadata.
                clients_env=prepare(IMAGE,root/'pg-tools')
                saved=facts()
                with patch.dict(os.environ,clients_env):
                    dump=backup_database(pg['source']['backup'],root/'release2.ksubackup')
                    restored=restore_database(root/'release2.ksubackup',pg['restored']['admin'],'ksu_runtime','ksu_backup')
                assert dump['tables']==saved==restored['tables']==facts('restored') and len(saved)==16
                with patch.dict(os.environ,{'KSU_DATABASE_URL':pg['restored']['runtime'],'KSU_WORK_DIR':str(root/'restored-work')}):
                    restored_app=create_app('postgresql',origin,False)
                    try:
                        with TestClient(restored_app,base_url=origin,headers={'Origin':origin}) as c:
                            assert c.post('/api/login',json={'username':'inspector','password':accounts['inspector']}).status_code==200
                            assert next(s for s in c.get('/api/state').json()['sites'] if s['id']=='s1')['contacts']==site('s1')['contacts']
                    finally:restored_app.state.import_jobs.close()
                passed('pg17_backup_independent_restore_all_16_fingerprints_and_restarted_app')
                # Reverse only policies; do not restore an older DB or remove new passport data.
                saved=facts()
                bad_proof={'tables':{**saved,'records':{'count':-1,'sha256':'0'*64}}}
                try:change_policies(pg['source']['admin'],rollback=True,proof=bad_proof)
                except Exception as error:
                    assert getattr(error,'code',None)=='PG_SITE_POLICY_BACKUP_NOT_CURRENT'
                else:raise AssertionError('Changed backup proof was accepted')
                assert facts()==saved
                assert change_policies(pg['source']['admin'],rollback=True,proof=restored)['tables']==saved
                passed('policy_change_refuses_noncurrent_verified_backup_without_modifying_data')
                old_read="""
import json,sys
from server.app import create_app
from fastapi.testclient import TestClient
v=json.load(sys.stdin);app=create_app('postgresql',v['origin'],False)
try:
 with TestClient(app,base_url=v['origin'],headers={'Origin':v['origin']}) as c:
  r=c.post('/api/login',json={'username':'manager','password':v['password']});assert r.status_code==200
  c.headers['X-CSRF-Token']=r.json()['csrf'];state=c.get('/api/state').json()
  s=next(s for s in state['sites'] if s['id']=='s1');assert s['isArchived'] and len(s['contacts'])==2
  assert any(i['id']=='act' for i in state['inspections'])
  assert c.get('/api/reports/xlsx').status_code==200
  r=c.post('/api/changes',json={'mutationId':'rollback-new-safe-finding','changes':[{'collection':'findings','id':'rollback-new-safe-finding','expectedVersion':0,'data':{'siteId':'s1','title':'DEMO rollback write'}}]});assert r.status_code==200
finally:app.state.import_jobs.close()
"""
                rollback_run=subprocess.run([sys.executable,'-c',old_read],cwd=root,env={**os.environ,'PYTHONPATH':str(production)},
                    input=json.dumps({'origin':origin,'password':accounts['manager']}),text=True,capture_output=True,timeout=60)
                assert rollback_run.returncode==0,'Previous production code rollback check failed: '+rollback_run.stderr[-2000:]
                after=facts();assert change_policies(pg['source']['admin'])['tables']==after
                assert any(f['id']=='rollback-new-safe-finding' for f in state()['findings'])
                passed('policy_rollback_previous_production_reads_and_writes_new_data_then_reupgrade')
                legacy_env={k:v for k,v in os.environ.items() if k not in ('KSU_OFFLINE_MODE','KSU_SCHEMA_MODE','KSU_DEPLOYMENT_PROFILE')}
                legacy_env.update(KSU_WRITEOFF_ANALYTICS_ENABLED='off',KSU_INVENTORY_PLAN_ENABLED='off',KSU_TEST_PG_ADMIN_DSN=pg['source']['root'],
                    KSU_TEST_PG_RUNTIME_DSN=pg['source']['runtime'])
                upstream=subprocess.run([sys.executable,'-m','unittest','-v','tests.test_postgres',
                    'tests.test_offline_release.PostgreSQLRelease','tests.test_viewer.PostgreSQLViewer'],env=legacy_env,
                    text=True,capture_output=True,timeout=240)
                print(upstream.stdout+upstream.stderr,flush=True)
                assert upstream.returncode==0,'Real PostgreSQL regression suite failed'
                passed('existing_pg_api_offline_and_viewer_regressions_on_actual_postgresql17')
                from tests.clean_pg_acceptance import run as clean_run
                with patch.dict(os.environ,{**clients_env,'KSU_INVENTORY_PLAN_ENABLED':'off'}):
                    clean=clean_run()
                assert clean['clean_initialization'] and clean['backup_restore_all_16_tables']
                passed('new_clean_production_setup_two_accounts_without_inspector_assignments_and_restore')
            finally:
                for c in clients.values():c.close()
                app.state.import_jobs.close()
    report={'complete':True,'synthetic_only':True,'checks':checks,'browser_errors':errors,'physical_android_tested':False,'production_touched':False}
    (out/'report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2))
    # A compact preview is a contact sheet of actual screenshots, not a mockup.
    images=[]
    for path in sorted(out.glob('*.png')):
        im=Image.open(path).convert('RGB');im.thumbnail((480,400))
        tile=Image.new('RGB',(500,430),'white');tile.paste(im,((500-im.width)//2,25))
        ImageDraw.Draw(tile).text((12,8),path.stem,fill='black');images.append(tile)
    sheet=Image.new('RGB',(1000,430*((len(images)+1)//2)),'#dce2e9')
    for index,tile in enumerate(images):sheet.paste(tile,((index%2)*500,(index//2)*430))
    sheet.save(out/'screenshots-preview.jpg',quality=78)
    print('SCREENSHOT_PREVIEW:'+base64.b64encode((out/'screenshots-preview.jpg').read_bytes()).decode(),flush=True)
    return report


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--output',required=True);args=p.parse_args()
    print(json.dumps(run(args.output),ensure_ascii=False))
