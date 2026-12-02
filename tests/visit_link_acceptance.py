"""Issue45: real PG17 roles, UI, races, independent restore and code-only rollback."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch
from uuid import uuid4

import psycopg
import uvicorn
from playwright.sync_api import sync_playwright,expect
from fastapi.testclient import TestClient
from deploy.release_candidate.bundle import export,verify
from server.pg_admin import fingerprints
from server.pg_backup import backup_database,restore_database
from tests.managed_pg_environment import environment
from tests.pg_environment import IMAGE,unused_port
from tests.pg_tools import prepare
from tests.test_visit_link import VisitLinks
from tests.writeoff_environment import pilot

PRODUCTION='dac079effb7892e7e96e776c50c08c3ddccabbb6'
PR48='5f6e6bdc35333c10794fc0010cf1773f23c8e0e0'


def run(output):
    out=Path(output);out.mkdir(parents=True,exist_ok=True)
    checks={};errors=[];port=unused_port();origin=f'http://127.0.0.1:{port}'
    def passed(name):
        checks[name]=True;print('PASS: '+name,flush=True)
    with tempfile.TemporaryDirectory(prefix='issue45-synthetic-') as folder:
        root=Path(folder);old={}
        for sha in (PRODUCTION,PR48):
            old[sha]=root/sha;export(sha,old[sha],'postgresql');assert verify(old[sha])==sha
        clients=prepare(IMAGE,root/'pg17-tools')
        # Reuse the production-role fixture, but restore to a separate PG server/container.
        with patch.dict(os.environ,clients),patch('tests.writeoff_environment.environment',lambda **_:environment(one_cluster=False)),pilot(origin) as (app,accounts,pg):
            qa=VisitLinks('test_existing_act_links_once_with_audit_and_unchanged_history');qa.app=app
            def client(username,password):
                result=TestClient(app,base_url=origin,headers={'Origin':origin})
                response=result.post('/api/login',json={'username':username,'password':password})
                assert response.status_code==200,response.text
                result.headers['X-CSRF-Token']=response.json()['csrf']
                return result
            qa.client=client
            qa.manager=qa.client('manager',accounts['manager']['password'])
            qa.inspector=qa.client('inspector',accounts['inspector']['password'])
            viewer=qa.client('viewer',accounts['viewer']['password'])
            def facts(kind='source'):
                with psycopg.connect(pg[kind]['admin']) as con:
                    con.execute('set transaction isolation level repeatable read read only')
                    return fingerprints(con,True)
            def history_rows():
                with psycopg.connect(pg['source']['admin']) as con:
                    return con.execute('select * from ksu.audit order by seq').fetchall()
            def old_read(sha,visit,act,mutation,expected):
                code="""
import json,sys
from server.app import create_app
from fastapi.testclient import TestClient
v=json.load(sys.stdin);app=create_app('postgresql',v['origin'],False)
try:
 with TestClient(app,base_url=v['origin'],headers={'Origin':v['origin']}) as c:
  r=c.post('/api/login',json={'username':'manager','password':v['password']});assert r.status_code==200
  c.headers['X-CSRF-Token']=r.json()['csrf']
  state=c.get('/api/state').json()
  x=next(x for x in state['visits'] if x['id']==v['visit'])
  assert x['status']==v['expected']
  assert next(x for x in state['inspections'] if x['id']==v['act'])
  if v['expected']=='completed':
   assert x['inspectionId']==v['act']
   assert c.get('/api/receipts/'+v['mutation']).json()['committed']
  for role in ('inspector','viewer'):
   assert c.post('/api/login',json={'username':role,'password':v['accounts'][role]['password']}).status_code==200
   assert c.get('/api/state').status_code==200
 print('PASS: previous application reads same PG without data restore')
finally:app.state.import_jobs.close()
"""
                result=subprocess.run([sys.executable,'-c',code],cwd=root,
                    env={**os.environ,'PYTHONPATH':str(old[sha]),'KSU_WORK_DIR':str(root/'rollback-work')},
                    input=json.dumps({'origin':origin,'password':accounts['manager']['password'],'accounts':accounts,
                                      'visit':visit['id'],'act':act['id'],'mutation':mutation,'expected':expected}),
                    text=True,capture_output=True,timeout=60)
                assert result.returncode==0,result.stdout+result.stderr
            try:
                # The exact base behavior is tested against the future database before any correction.
                v=qa.visit(qa.manager);a=qa.act();body=qa.body(v,a)
                start=facts();old_read(PRODUCTION,v,a,body['mutationId'],'planned');assert facts()==start
                passed('production_base_reads_existing_schema_without_migration')
                first=qa.link(v,a,body=body);assert first.status_code==200,first.text
                assert qa.link(v,a,body=body).json()==first.json()
                assert qa.link(v,a).status_code==409
                assert qa.link(v,a,qa.inspector).status_code==403
                assert qa.link(v,a,viewer).status_code==403
                passed('pg_manager_only_idempotent_link_and_terminal_protection')
                after=facts()
                for table in start:
                    if table not in ('records','audit','operation_receipts'):assert after[table]==start[table],table
                assert len(qa.state()['inspections'])==1 and not qa.state()['findings']
                passed('pg_only_visit_and_new_audit_receipt_change')
                for sha in (PRODUCTION,PR48):old_read(sha,v,a,body['mutationId'],'completed')
                assert facts()==after
                passed('production_and_pr48_code_only_rollback_reads_linked_visit_and_receipt')

                # Validate wrong site, author, day and stale versions through production runtime.
                p=qa.visit(qa.manager,ident='validation')
                for act in (qa.act('foreign-site',qa.manager,siteId='s2'),qa.act('foreign-author',qa.manager),qa.act('foreign-day',date='2026-11-05')):
                    assert qa.link(p,act).status_code==422
                assert qa.link(p,{**a,'version':a['version']+1}).status_code==409
                stale=qa.body(p,a);stale['expectedVersion']+=1
                assert qa.link(p,a,body=stale).status_code==409
                assert not qa.candidates(p).json()['candidates']
                passed('pg_site_author_day_versions_and_already_linked_filters')
                moved=qa.edit(p,qa.manager,date='2026-11-05').json()['visits']
                p=next(x for x in moved if x['id']=='validation')
                day=next(x for x in qa.state()['inspections'] if x['id']=='foreign-day')
                assert qa.link(p,day).status_code==200
                passed('pg_separate_explicit_date_correction')

                r1=qa.visit(qa.manager,ident='race-a');r2=qa.visit(qa.manager,ident='race-b');race_act=qa.act('race-act')
                with ThreadPoolExecutor(max_workers=2) as pool:
                    codes=list(pool.map(lambda v:qa.link(v,race_act).status_code,[r1,r2]))
                assert sorted(codes)==[200,409],codes
                target=qa.visit(qa.manager,ident='race-target')
                acts=[qa.act('race-act-a'),qa.act('race-act-b')]
                with ThreadPoolExecutor(max_workers=2) as pool:
                    codes=list(pool.map(lambda a:qa.link(target,a).status_code,acts))
                assert sorted(codes)==[200,409],codes
                passed('pg_cross_connection_races_same_visit_and_same_act')

                # Include immutable failure, photo and question snapshots, not only an empty act.
                photo=qa.photo();item=qa.inspection('ui-act')
                item['data']['results'][0].update(status='fail',comment='ДЕМО · Замечание для проверки связи',photo=photo)
                finding={'collection':'findings','id':'ui-finding','expectedVersion':0,'data':{
                    'siteId':'s1','inspectionId':'ui-act','questionId':item['data']['results'][0]['questionId'],
                    'section':'ДЕМО','title':'ДЕМО · Сохранить историю','description':'ДЕМО · Не дублировать',
                    'photo':photo,'severity':'medium','status':'open'}}
                response=qa.inspector.post('/api/changes',json={'mutationId':uuid4().hex,'changes':[item,finding]})
                assert response.status_code==200,response.text
                qa.act('ui-act-choice')
                ui_visit=qa.visit(qa.manager,ident='ui-visit')
                no_candidates=qa.visit(qa.manager,ident='no-candidates',date='2026-12-01')
                qa.visit(qa.manager,ident='mobile-visit')
                state_before=qa.state();history_before=history_rows()
                before_counts=(len(state_before['inspections']),len(state_before['findings']))
                server=uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=port,log_level='error',access_log=False))
                thread=threading.Thread(target=server.run,daemon=True);thread.start()
                for _ in range(100):
                    if server.started:break
                    time.sleep(.1)
                assert server.started
                try:
                    with sync_playwright() as pw:
                        browser=pw.chromium.launch(headless=True)
                        ctx=browser.new_context(viewport={'width':1440,'height':1000})
                        page=ctx.new_page();page.on('pageerror',lambda e:errors.append(str(e)))
                        def login(role):
                            page.goto(origin)
                            page.locator('#login-form, .workspace').first.wait_for()
                            if page.locator('.workspace').count():page.locator('[data-action=logout]').click()
                            page.locator('#username').fill(role)
                            page.locator('#password').fill(accounts[role]['password'])
                            page.locator('#login-form button').click();expect(page.locator('.workspace')).to_be_visible()
                            page.evaluate("navTo('schedule')")
                        def action(ident):
                            return page.locator('[data-action=link-existing-inspection][data-id='+ident+']')
                        login('manager');action('no-candidates').click()
                        expect(page.locator('#visit-link-form')).to_contain_text('Есть акты с другой датой')
                        assert page.locator('[data-action=confirm-inspection-link]').count()==0
                        page.locator('[data-action=close-modal]').last.click()
                        passed('ui_no_candidate_reason_and_no_implicit_date_change')
                        action('ui-visit').click()
                        radios=page.locator('#visit-link-form input[type=radio]')
                        expect(radios.first).to_be_visible()
                        assert radios.count()>=2
                        assert page.locator('#visit-link-form input:checked').count()==0
                        page.screenshot(path=str(out/'desktop-link.png'))
                        page.locator('#visit-link-form input[value=ui-act]').check()
                        page.on('dialog',lambda dialog:dialog.accept())
                        bodies=[]
                        def lost_reply(route):
                            bodies.append(route.request.post_data_json)
                            response=route.fetch()
                            if len(bodies)==1:
                                assert response.status==200
                                route.abort('failed')
                            else:route.fulfill(response=response)
                        page.route('**/api/visits/ui-visit/link-inspection',lost_reply)
                        page.evaluate("""() => {const b=document.querySelector('[data-action=confirm-inspection-link]');b.click();b.click()}""")
                        expect(page.locator('[data-visit-link-status]')).to_contain_text('повторите',ignore_case=True)
                        assert len(bodies)==1
                        page.locator('[data-action=confirm-inspection-link]').click()
                        expect(page.locator('#visit-link-form')).to_have_count(0)
                        assert len(bodies)==2 and bodies[0]==bodies[1]
                        row=page.locator('tr').filter(has=page.locator('[data-action=audit-detail][data-id=ui-act]'))
                        expect(row).to_contain_text('Выполнен')
                        expect(row).not_to_contain_text('Просрочено')
                        page.screenshot(path=str(out/'completed-plan.png'))
                        passed('ui_explicit_choice_lost_success_retry_double_click_no_duplicates')
                        after_state=qa.state()
                        assert (len(after_state['inspections']),len(after_state['findings']))==before_counts
                        for key in ('inspections','findings'):assert after_state[key]==state_before[key]
                        assert history_rows()[:len(history_before)]==history_before
                        assert qa.inspector.get(photo).status_code==200
                        assert viewer.get(photo).status_code==200
                        passed('ui_history_photos_findings_unchanged_and_overdue_removed')
                        for role in ('inspector','viewer'):
                            login(role);expect(page.locator('[data-action=link-existing-inspection]')).to_have_count(0)
                        passed('ui_inspector_and_viewer_have_no_link_action')
                        mobile=browser.new_context(viewport={'width':412,'height':915},is_mobile=True,has_touch=True,device_scale_factor=1)
                        phone=mobile.new_page();phone.goto(origin)
                        phone.locator('#username').fill('manager');phone.locator('#password').fill(accounts['manager']['password'])
                        phone.locator('#login-form button').click();expect(phone.locator('.workspace')).to_be_visible()
                        phone.evaluate("navTo('schedule')")
                        phone.locator('[data-action=link-existing-inspection][data-id=mobile-visit]').click()
                        phone.locator('#visit-link-form input[value=ui-act-choice]').check()
                        assert phone.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
                        phone.screenshot(path=str(out/'android-link.png'))
                        phone.on('dialog',lambda dialog:dialog.accept())
                        phone.locator('[data-action=confirm-inspection-link]').click()
                        expect(phone.locator('#visit-link-form')).to_have_count(0)
                        row=phone.locator('tr').filter(has=phone.locator('[data-action=audit-detail][data-id=ui-act-choice]'))
                        expect(row).to_contain_text('Выполнен')
                        expect(row).not_to_contain_text('Просрочено')
                        final_state=qa.state()
                        for key in ('inspections','findings'):assert final_state[key]==state_before[key]
                        mobile.close();ctx.close();browser.close()
                        passed('ui_android_touch_selection_link_and_unchanged_acts')
                finally:server.should_exit=True;thread.join(timeout=10)
                before_backup=facts();archive=root/'synthetic.ksubackup'
                dumped=backup_database(pg['source']['backup'],archive)
                restored=restore_database(archive,pg['restored']['admin'],'ksu_runtime','ksu_backup')
                assert restored['verified'] and restored['package_sha256']==dumped['sha256']
                assert facts('restored')==before_backup and facts()==before_backup
                assert len(restored['tables'])==16
                # Do not publish even synthetic backups/credentials; only aggregate proof.
                archive.unlink()
                passed('independent_pg17_restore_all_16_tables_and_unchanged_source')
                assert not errors,errors
                report={'checks':checks,'browser_errors':errors,'synthetic_only':True,'schema_migrations':False,
                        'development_base':PR48,'last_known_production':PRODUCTION,
                        'production_verified_live':False,'restored_tables':len(restored['tables'])}
                (out/'result.json').write_text(json.dumps(report,indent=2,ensure_ascii=False)+'\n')
                return report
            finally:qa.manager.close();qa.inspector.close();viewer.close()


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--output',required=True)
    print(json.dumps(run(parser.parse_args().output),ensure_ascii=False))
