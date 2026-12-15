"""One synthetic PostgreSQL17 lifecycle plus a compact real UI demonstration."""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
import io
import json
import os
from pathlib import Path
import tempfile
import threading
import time
from unittest.mock import patch
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
import uvicorn
from fastapi.testclient import TestClient
from playwright.sync_api import sync_playwright, expect
from server.database import now
from server.postgres_backend import Connection
from server.pg_admin import fingerprints
from server.pg_backup import backup_database, restore_database
from server.decision_versions import initial_document
from server.statement_domain import digest, statement_key
from tests.writeoff_environment import pilot
from tests.pg_environment import unused_port, IMAGE
from tests.pg_tools import prepare
from tests.test_writeoff_statements import line, source, workbook

def run(output):
    out=Path(output);out.mkdir(parents=True,exist_ok=True)
    checks={};errors=[]
    def passed(name):
        checks[name]=True
        (out/'report.json').write_text(json.dumps({'complete':False,'synthetic_only':True,'checks':checks,'browser_errors':errors,'production_accessed':False},indent=2))
        print('PASS: '+name,flush=True)
    port=unused_port();origin=f'http://127.0.0.1:{port}'
    with pilot(origin,independent_restore=True) as (app,accounts,pg):
        with TestClient(app,base_url=origin,headers={'Origin':origin}) as manager:
            login=manager.post('/api/login',json={'username':'manager','password':accounts['manager']['password']})
            assert login.status_code==200
            manager.headers['X-CSRF-Token']=login.json()['csrf']
            assert manager.get('/api/writeoff-statements').json()['total']==0
            def header(**values):
                return {'siteId':'s1','date':'2031-04-03','document':'ДЕМО · Акт-A','reportPeriod':'2031-Q2',**values}
            def create(rows=None,h=None):
                body={'operationId':uuid4().hex,'header':h or header(),'rows':rows or [line()]}
                r=manager.post('/api/writeoff-statements',json=body)
                assert r.status_code==200,('create',r.status_code,r.text)
                return r.json()['id'],body
            def detail(key):
                r=manager.get('/api/writeoff-statements/'+key,params={'limit':100})
                assert r.status_code==200,r.text
                return r.json()
            def wait(ident):
                for _ in range(600):
                    j=manager.get('/api/decision-imports/'+ident).json()
                    if j['status'] not in ('inspecting','checking','committing'):return j
                    time.sleep(.025)
                raise AssertionError('Synthetic import deadline')
            def upload(content):
                r=manager.post('/api/decision-imports',content=content,headers={'X-KSU-Filename':'SYNTHETIC.xlsx'})
                assert r.status_code==200
                ident=r.json()['id'];assert wait(ident)['status']=='uploaded'
                r=manager.post('/api/decision-imports/'+ident+'/preview',json={
                    'reportPeriod':'2031-Q2','siteAliases':{'ДЕМО · Север':'s1','ДЕМО · Юг':'s2'},'aliasesConfirmed':True})
                assert r.status_code==200
                job=wait(ident);assert job['status']=='ready',job.get('message')
                return ident,job
            def commit(ident,job=None):
                endpoint='statement-confirm' if job and job['statementPlan']['confirmationRequired'] else 'commit'
                body={'token':job['statementPlan']['token']} if endpoint=='statement-confirm' else {}
                r=manager.post('/api/decision-imports/'+ident+'/'+endpoint,json=body)
                assert r.status_code==200,r.text
                job=wait(ident);assert job['status']=='done',job.get('message')
                return job
            key,request=create([line(decision='ДЕМО · Решение\nhttps://bitrix.example.invalid/tasks/42')])
            assert manager.post('/api/writeoff-statements',json=request).json()['duplicate']
            assert manager.get('/api/state').json()['inventories']==[]
            first=detail(key)
            body={'operationId':uuid4().hex,'expectedRevision':first['revision'],'header':header(),
                  'rows':[{'recordId':first['rows'][0]['id'],'reimbursed':'17,00'}]}
            assert manager.post('/api/writeoff-statements/'+key,json=body).status_code==200
            assert manager.post('/api/writeoff-statements/'+key,json=body).json()['duplicate']
            assert detail(key)['metrics']['reimbursed']['value']=='17.00'
            conflict={**body,'operationId':uuid4().hex}
            assert manager.post('/api/writeoff-statements/'+key,json=conflict).status_code==409
            passed('empty_register_manual_create_atomic_append_versions_replay_and_conflict')

            file=workbook([source(reimbursed='17',decision='ДЕМО · Решение\nhttps://bitrix.example.invalid/tasks/42')])
            ident,job=upload(file);commit(ident,job)
            assert detail(key)['totalRows']==1
            d=detail(key);body.update(operationId=uuid4().hex,expectedRevision=d['revision'],rows=[{'recordId':d['rows'][0]['id'],'reimbursed':'19'}])
            assert manager.post('/api/writeoff-statements/'+key,json=body).status_code==200
            ident,job=upload(file);assert commit(ident)['duplicate'];assert detail(key)['metrics']['reimbursed']['value']=='19'
            ident,job=upload(workbook([source(reimbursed='23',decision='ДЕМО · Решение\nhttps://bitrix.example.invalid/tasks/42'),source(sourceId='synthetic-extra',toolType='ДЕМО · Пила',cost='13')]))
            assert job['statementPlan']['ready'] and job['statementPlan']['confirmationRequired']
            commit(ident,job)
            assert detail(key)['totalRows']==2
            assert detail(key)['metrics']['reimbursed']['value']=='30'
            global_rows=manager.get('/api/writeoff-statements').json()['rows']
            site_rows=manager.get('/api/writeoff-statements',params={'site':'s1'}).json()['rows']
            assert global_rows==site_rows
            passed('manual_excel_reconciliation_preserves_edits_and_both_registers_match')

            # Simulate already-loaded v4 rows in one physical document with two dates.
            signature=digest('synthetic-legacy-only')
            with psycopg.connect(pg['source']['admin'],row_factory=dict_row) as raw:
                con=Connection(raw);con.execute("set local search_path=ksu,pg_catalog")
                con.execute("select set_config('ksu.actor',?,true)",('manager',))
                con.execute('insert into imports values(?,?,?,?)',(signature,'manager','{}',now()))
                seen=set()
                for n,day in enumerate(('2031-02-01','2031-02-02'),1):
                    data=source(sourceId='legacy-'+str(n),document='ДЕМО · Общий номер',date=day,siteId='s2',site='ДЕМО · Юг',reportPeriod='2031-Q1',cost=str(n+20))
                    ident=uuid4().hex
                    con.execute('insert into decision_records values(?,?,?,?,?,?,?,?)',(ident,signature,signature,'Ввод_списаний',n,'s2','manager',json.dumps(data,ensure_ascii=False)))
                    doc,version=initial_document(con,signature,'s2',data,accounts['manager'],now(),seen)
                    con.execute('insert into decision_entries values(?,?,?,?,?)',(ident,doc,version,'s2',None))
            a=statement_key('s2','2031-02-01','ДЕМО · Общий номер');b=statement_key('s2','2031-02-02','ДЕМО · Общий номер')
            before_statement=detail(b);before=before_statement['rows']
            ident,job=upload(workbook([source(sourceId='legacy-1',document='ДЕМО · Общий номер',date='2031-02-01',site='ДЕМО · Юг',cost='27')]))
            commit(ident,job)
            assert detail(a)['metrics']['cost']['value']=='27'
            after_neighbour=detail(b)
            # Physical document head advances, but no neighbour source row/version
            # is replaced and the statement's optimistic token stays unchanged.
            assert [{k:v for k,v in r.items() if k!='currentVersion'} for r in after_neighbour['rows']]==[{k:v for k,v in r.items() if k!='currentVersion'} for r in before]
            assert after_neighbour['revision']==before_statement['revision']
            override=manager.post('/api/writeoff-analytics/documents/'+doc+'/inventory-date',json={
                'expectedVersion':detail(b)['rows'][0]['currentVersion'],'mode':'exclude','date':None,
                'reason':'ДЕМО · Историческая отметка для сверки','mutationId':uuid4().hex})
            assert override.status_code==200,override.text
            assert detail(a)['date']=='2031-02-01' and detail(b)['date']=='2031-02-02'
            assert detail(a)['reviewRows'] and detail(b)['reviewRows']
            passed('legacy_multi_date_document_scoped_replacement_and_override_history_preserved')

            # No partial records/imports/audit after an invalid multi-line write.
            with psycopg.connect(pg['source']['admin']) as con:before=fingerprints(con,True)
            bad={'operationId':uuid4().hex,'header':header(document='ДЕМО · Invalid'),'rows':[line(),{'toolType':''}]}
            assert manager.post('/api/writeoff-statements',json=bad).status_code==422
            with psycopg.connect(pg['source']['admin']) as con:assert fingerprints(con,True)==before
            concurrent=[{'operationId':uuid4().hex,'header':header(document='ДЕМО · Concurrent'),'rows':[line()]} for _ in range(2)]
            with ThreadPoolExecutor(max_workers=2) as pool:
                codes=list(pool.map(lambda p:manager.post('/api/writeoff-statements',json=p).status_code,concurrent))
            assert sorted(codes)==[200,409],codes
            with TestClient(app,base_url=origin,headers={'Origin':origin}) as inspector,TestClient(app,base_url=origin,headers={'Origin':origin}) as viewer:
                for role,client in [('inspector',inspector),('viewer',viewer)]:
                    r=client.post('/api/login',json={'username':role,'password':accounts[role]['password']})
                    assert r.status_code==200;client.headers['X-CSRF-Token']=r.json()['csrf']
                assert inspector.get('/api/writeoff-statements',params={'site':'s2'}).json()['total']==2
                assert inspector.post('/api/writeoff-statements',json=concurrent[0]).status_code==403
                assert viewer.get('/api/writeoff-statements').status_code==403
                assert viewer.post('/api/writeoff-statements',json=concurrent[0]).status_code==403
            with app.state.db.connect(accounts['viewer']) as con:
                assert con.execute('select count(*) from decision_records').fetchone()[0]==0
            denied=False
            try:
                with app.state.db.connect(accounts['inspector']) as con:
                    con.execute("update users set role='manager' where id='inspector'")
            except psycopg.Error:denied=True
            assert denied
            passed('postgresql_api_rls_manager_only_financial_writes_atomic_failure_and_concurrent_uniqueness')

            # Three quarterly series with a genuine zero and a deliberately absent Q3.
            create([line(residual='10')],header(document='ДЕМО · График-I',date='2031-01-11',reportPeriod='2031-Q1'))
            create([line(residual='0',quantity='0',cost='0')],header(document='ДЕМО · График-IV',date='2031-10-11',reportPeriod='2031-Q4'))
            year=manager.get('/api/writeoff-statements-overview',params={'year':2031}).json()
            assert year['hasData'] and year['basis'].startswith('Год инвентаризации')
            assert not manager.get('/api/writeoff-statements-overview',params={'year':2032}).json()['hasData']
            for ext in ('csv','xlsx'):
                response=manager.get('/api/writeoff-statements/'+key+'/export.'+ext,params={'limit':1})
                assert response.status_code==200 and response.content
            passed('inventory_year_overview_missing_quarter_zero_and_all_page_exports')

            # Read-only backup and an independent restore include the new immutable versions.
            with tempfile.TemporaryDirectory(prefix='synthetic-statement-backup-') as folder:
                root=Path(folder)
                with patch.dict(os.environ,prepare(IMAGE,root/'tools')):
                    package=backup_database(pg['source']['backup'],root/'snapshot.ksubackup')
                    restored=restore_database(root/'snapshot.ksubackup',pg['restored']['admin'],'ksu_runtime','ksu_backup')
                    assert restored['verified'] and len(restored['tables'])==16
                    assert restored['tables']==package['tables']
            passed('independent_pg17_backup_restore_all_16_business_tables_with_new_versions')

            server=uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=port,log_level='error',access_log=False))
            thread=threading.Thread(target=server.run,daemon=True);thread.start()
            for _ in range(100):
                if server.started:break
                time.sleep(.1)
            else:raise AssertionError('Synthetic UI startup failed')
            try:
                with sync_playwright() as p:
                    browser=p.chromium.launch(headless=True)
                    ctx=browser.new_context(viewport={'width':1500,'height':1050},accept_downloads=True,
                                            record_video_dir=str(out/'video'),record_video_size={'width':1280,'height':900})
                    page=ctx.new_page();page.on('pageerror',lambda e:errors.append(e.stack or str(e)))
                    page.goto(origin)
                    page.locator('input[name=username]').fill('manager')
                    page.locator('input[name=password]').fill(accounts['manager']['password'])
                    page.locator('button[type=submit]').click()
                    expect(page.locator('[data-ws-overview-year]')).to_be_visible(timeout=20000)
                    page.locator('[data-ws-overview-year]').select_option('2031')
                    expect(page.locator('.ws-paid')).to_contain_text('₽')
                    page.screenshot(path=str(out/'01-overview.png'),full_page=False)
                    page.locator('[data-ws-overview]').click()
                    expect(page.locator('#ws-register')).to_be_visible(timeout=20000)
                    expect(page.locator('[data-action=report-pdf]')).to_have_count(0)
                    expect(page.locator('[data-ws-tab=register]')).to_have_class('active')
                    page.screenshot(path=str(out/'02-register.png'),full_page=False)
                    page.locator('button[data-ws-open="'+key+'"]').click()
                    expect(page.locator('.ws-position-table')).to_be_visible(timeout=20000)
                    expect(page.locator('.ws-position-table thead th')).to_have_count(19)
                    page.screenshot(path=str(out/'03-statement.png'),full_page=False)
                    page.locator('[data-wo-action=review-rows]').click()
                    expect(page.locator('[data-ws-matches]')).to_be_checked()
                    page.locator('[data-ws-matches]').uncheck()
                    page.locator('[data-wo-action=add]').click()
                    expect(page.locator('#ws-editor')).to_be_visible()
                    page.locator('[data-ws-field=toolType]').fill('ДЕМО · Добавленная вручную рулетка')
                    page.locator('[data-ws-field=quantity]').fill('0')
                    page.locator('[data-ws-field=cost]').fill('0')
                    page.locator('[data-ws-field=residual]').fill('0')
                    page.screenshot(path=str(out/'04-add-position.png'),full_page=False)
                    page.locator('[data-ws-field=cost]').fill('invalid')
                    page.locator('[data-wo-action=save-editor]').click()
                    expect(page.locator('#wo-feedback')).to_contain_text('Некорректное число',timeout=20000)
                    expect(page.locator('[data-ws-field=cost]')).to_have_value('invalid')
                    expect(page.locator('[data-ws-field=cost]')).to_be_enabled()
                    page.locator('[data-ws-field=cost]').fill('0')
                    page.locator('[data-wo-action=save-editor]').click()
                    expect(page.locator('#ws-editor')).to_have_count(0,timeout=20000)
                    expect(page.locator('.ws-position-table')).to_contain_text('ДЕМО · Добавленная вручную рулетка',timeout=20000)
                    page.locator('[data-wo-action=back]').click()
                    expect(page.locator('#ws-register')).to_be_visible(timeout=20000)
                    page.locator('[data-wo-action=clear]').click()
                    page.locator('[data-ws-tab=graphs]').click()
                    expect(page.locator('[data-ws-chart]')).to_have_count(4,timeout=20000)
                    for group in ('tools','reasons','sites'):
                        page.locator('[data-ws-group="'+group+'"]').click()
                        expect(page.locator('[data-ws-chart]')).to_have_count(4)
                    page.locator('[data-ws-values]').uncheck();expect(page.locator('.ws-values')).to_have_count(0)
                    page.locator('[data-ws-group=tools]').click();expect(page.locator('[data-ws-values]')).not_to_be_checked()
                    page.locator('[data-ws-values]').check();expect(page.locator('.ws-values')).to_have_count(4)
                    page.screenshot(path=str(out/'05-graphs.png'),full_page=True)
                    page.locator('[data-nav=sites]').click()
                    page.locator('[data-action=site-detail][data-id=s1]').first.click()
                    expect(page.locator('#ws-register')).to_be_visible(timeout=20000)
                    expect(page.locator('[data-ws-filter=site]')).to_have_count(0)
                    expect(page.locator('#site-passport-history')).to_be_visible()
                    assert page.locator('.site-passport').count()
                    page.locator('button[data-ws-open="'+key+'"]').click()
                    expect(page.locator('.ws-position-table')).to_be_visible(timeout=20000)
                    page.set_viewport_size({'width':390,'height':844})
                    expect(page.locator('.ws-position-cards')).to_be_visible()
                    expect(page.locator('.ws-position-wrap')).not_to_be_visible()
                    page.wait_for_function("()=>document.querySelector('.sidebar').getBoundingClientRect().right<=1")
                    page.evaluate("()=>{document.querySelector('.ws-position-cards article').scrollIntoView({block:'start'});scrollBy(0,-85)}")
                    page.screenshot(path=str(out/'06-mobile.png'),full_page=False,animations='disabled')
                    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth+2')
                    assert not errors,errors
                    ctx.close();browser.close()
            finally:
                server.should_exit=True;thread.join(timeout=10)
            passed('actual_ui_overview_register_statement_add_group_switch_labels_site_and_mobile')
    (out/'report.json').write_text(json.dumps({'complete':True,'synthetic_only':True,'checks':checks,'browser_errors':errors,'production_accessed':False},indent=2))
    # Small real screenshots can be inspected through the connector without a local executor.
    for name in ('01-overview.png','02-register.png','03-statement.png','04-add-position.png','05-graphs.png','06-mobile.png'):
        print('SYNTHETIC_SCREENSHOT '+name+' '+base64.b64encode((out/name).read_bytes()).decode(),flush=True)

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--output',required=True);run(parser.parse_args().output)
