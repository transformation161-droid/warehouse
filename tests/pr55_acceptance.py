"""Synthetic PG17: calendar periods, scoped complete acts, performance and 12 Excel charts."""
import argparse,base64,csv,hashlib,importlib.util,io,json,os,subprocess,sys,threading,time,types
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4
from decimal import Decimal
from openpyxl import load_workbook
from urllib.parse import urlsplit
import psycopg,uvicorn
from psycopg.rows import dict_row
from fastapi.testclient import TestClient
from playwright.sync_api import sync_playwright,expect
from server.database import now
from server.postgres_backend import Connection
from server.service import save_record
from server.statement_policy import apply
from server.statement_domain import canonical,statement_key,calendar_period
from server.writeoff_statements import detail,Query,write_version
from tests.writeoff_environment import pilot
from tests.pg_environment import unused_port
from tests.test_writeoff_statements import line,source,workbook
BASE='dbfd96bd565c0f1311dcfe2ff446503cb03a1cf2'
CHART_TITLES = {
    "sites": [
        "Динамика остаточной стоимости по объектам",
        "Динамика количества списаний по объектам",
        "Динамика полной стоимости по объектам",
        "Изменение остаточной стоимости по объектам"
    ],
    "tools": [
        "Динамика остаточной стоимости по типам",
        "Динамика количества списаний по типам",
        "Динамика полной стоимости по типам",
        "Изменение остаточной стоимости по типам"
    ],
    "reasons": [
        "Динамика остаточной стоимости по причинам",
        "Динамика количества списаний по причинам",
        "Динамика полной стоимости по причинам",
        "Изменение остаточной стоимости по причинам"
    ]
}


def check_chart_titles(page, group):
    headings = page.locator('[data-ws-chart] > h3')
    expect(headings).to_have_count(4)
    for heading in headings.all():
        expect(heading).to_be_visible()
    actual = headings.all_text_contents()
    assert actual == CHART_TITLES[group], (group, actual)
    return actual


def legacy():
    for name,path in [('pr54_analytics','server/writeoff_analytics.py'),('pr54_statements','server/writeoff_statements.py')]:
        code=subprocess.check_output(['git','show',BASE+':'+path],text=True)
        if name=='pr54_statements':code=code.replace('from .writeoff_analytics import','from .pr54_analytics import')
        module=types.ModuleType('server.'+name);module.__package__='server';sys.modules[module.__name__]=module;exec(compile(code,path,'exec'),module.__dict__)
    return module
def run(output):
    expect.set_options(timeout=30000)
    out=Path(output);out.mkdir(parents=True,exist_ok=True);report={'synthetic_only':True,'production_accessed':False}
    origin='http://127.0.0.1:'+str(unused_port())
    with pilot(origin) as (app,accounts,pg),patch.dict(os.environ,{'KSU_WRITEOFF_OWNER_ID':'manager','KSU_WRITEOFF_EDITOR_ID':'inspector'}):
        with psycopg.connect(pg['source']['admin']) as policy_connection:apply(policy_connection,'manager','inspector')
        with psycopg.connect(pg['source']['admin'],row_factory=dict_row) as raw:
            con=Connection(raw);con.execute('set local search_path=ksu,pg_catalog');con.execute("select set_config('ksu.actor','manager',true)")
            for i in range(3,16):save_record(con,accounts['manager'],'sites','s'+str(i),{'name':'ДЕМО · Объект '+str(i),'code':str(i),'storekeeper':'ДЕМО · МОЛ','pm':'ДЕМО · РП'},0)
            imports=[];docs=[];versions=[];records=[];entries=[]
            target=('s1','2026-11-30','ДЕМО · Полная ведомость');key=statement_key(*target);stamp=now()
            for site in range(1,16):
                for act in range(16):
                    sid='s'+str(site);day=f'2026-{(act%4)*3+1:02d}-{act//4+1:02d}';label=f'ДЕМО · Акт {site}-{act}'
                    if site==1 and act==0:sid,day,label=target
                    if site==15 and act==15:day='2025-10-04'
                    signature=uuid4().hex;doc=uuid4().hex;version=uuid4().hex
                    imports.append((signature,'manager','{}',stamp));docs.append((doc,sid,label,'manager',stamp,signature))
                    versions.append((version,doc,1,None,sid,'manager',stamp,'initial','ДЕМО',signature,'{}',version))
                    for n in range(300 if site==1 and act==0 else 120):
                        ident=uuid4().hex;q=(int(day[5:7])-1)//3
                        data={'sourceId':f'{site}-{act}-{n}','date':day,'document':label,'site':'ДЕМО · Объект '+str(site),
                              'reportPeriod':'2021-Q1',**line(toolType='ДЕМО · Тип '+str(n%15),reason=['Недостача','Износ','Повреждение','Утрата'][n%4],
                              residual=['10','0',None,'4'][q],cost='1234567.89',reimbursed=None if n%7==0 else '3.12')}
                        if n==299:data['decisionType']='Возмещение'
                        records.append((ident,signature,signature,'Ввод_списаний',n+2,sid,'manager',canonical(data)))
                        entries.append((ident,doc,version,sid,None))
            for table,rows in [('imports',imports),('decision_documents',docs),('decision_versions',versions),('decision_records',records),('decision_entries',entries)]:
                with raw.cursor().copy('COPY ksu.'+table+' FROM STDIN') as cp:
                    for row in rows:cp.write_row(row)
            # Real immutable successors in the target act; older rows remain stored.
            first=records[0];oldid=first[0];value=json.loads(first[-1]);doc=entries[0][1]
            for num in range(2):
                sig=uuid4().hex;con.execute('insert into imports values(?,?,?,?)',(sig,'manager','{}',stamp));newid=uuid4().hex
                change={'id':newid,'oldId':oldid,'statementId':key,'before':value,'data':{**value,'comment':'ДЕМО · версия '+str(num)},'source':'Вручную','fileSha':sig,'sheet':'Вручную','sourceRow':1}
                write_version(con,accounts['manager'],doc,sig,sig,'ДЕМО · исправление',[change]);oldid=newid;value=change['data']
            raw.execute('ANALYZE ksu.decision_records');raw.execute('ANALYZE ksu.decision_entries');raw.execute('ANALYZE ksu.decision_versions')
        db=app.state.db;actor=accounts['manager'];old=legacy()
        q=Query(targetSite=target[0],targetDate=target[1],targetDocument=target[2],reason='Недостача',matchesOnly=True)
        def measure(fn,query):
            count=0;sql_seconds=0;original=db.iterate;captured=[]
            def tracked(*args,**kwargs):
                nonlocal count,sql_seconds
                captured.append((args[1],args[2] if len(args)>2 else ()))
                t=time.perf_counter()
                for row in original(*args,**kwargs):
                    sql_seconds+=time.perf_counter()-t;count+=1;yield row;t=time.perf_counter()
            with patch.object(db,'iterate',tracked):
                t=time.perf_counter();value=fn(db,actor,key,query);elapsed=time.perf_counter()-t
            plan={}
            if captured:
                with db.connect(actor) as con:
                    raw_plan=con.execute('EXPLAIN (ANALYZE,BUFFERS,FORMAT JSON) '+captured[0][0],captured[0][1]).fetchone()[0][0]
                scans=[]
                def walk(node):
                    if node.get('Relation Name')=='decision_records':
                        scans.append({k:node.get(k) for k in ('Node Type','Actual Rows','Actual Loops','Rows Removed by Filter','Shared Hit Blocks','Shared Read Blocks')})
                    for child in node.get('Plans',[]):walk(child)
                walk(raw_plan['Plan'])
                plan={'execution_ms':raw_plan['Execution Time'],'planning_ms':raw_plan['Planning Time'],'source_scans':scans,'note':'separate warm EXPLAIN sample; not subtracted from first request'}
            return value,{'seconds':elapsed,'fetched_rows':count,'sql_fetch_seconds':sql_seconds,'python_and_connection_overhead_seconds':elapsed-sql_seconds,'sql_plan':plan}
        baseline,before=measure(old.detail,old.Query())
        fast,after=measure(detail,q);fallback,fallback_time=measure(detail,Query())
        assert fast['rowCount']==fast['totalRows']==300 and len(fast['rows'])==25
        assert fast['metrics']==baseline['metrics']==fallback['metrics']
        assert before['fetched_rows']>20000 and after['fetched_rows']==fallback_time['fetched_rows']==300
        assert fast['reportPeriods']==['2026-Q4'] and not fast['periodMismatch']
        report['performance']={'before':before,'after':after,'direct_link':fallback_time,'target_rows':300,'interactive_target_met':after['seconds']<2}
        print('PERFORMANCE '+json.dumps(report['performance']),flush=True)
        def originals():
            with psycopg.connect(pg['source']['admin']) as con:
                return dict(con.execute('select id,data from ksu.decision_records').fetchall())
        frozen=originals()
        with TestClient(app,base_url=origin,headers={'Origin':origin}) as manager:
            login=manager.post('/api/login',json={'username':'manager','password':accounts['manager']['password']});manager.headers['X-CSRF-Token']=login.json()['csrf']
            reg=manager.get('/api/writeoff-statements',params={'reportYear':2026,'reason':'Недостача'}).json()
            assert reg['reportYears']==[2025,2026] and reg['graphYear']==2026
            url='/api/writeoff-statements/'+key
            response=manager.get(url,params={'reason':'Недостача','matchesOnly':'true'});assert response.status_code==200
            assert response.json()['totalRows']==300 and len({r['reason'] for r in response.json()['rows']})>1
            csv_response=manager.get(url+'/export.csv',params={'reason':'Недостача','matchesOnly':'true'})
            assert len(list(csv.reader(io.StringIO(csv_response.content.decode('utf-8-sig')),delimiter=';')))==301
            current_sources=originals()
            assert all(current_sources[ident]==data for ident,data in frozen.items())
            xlsx=manager.get(url+'/export.xlsx',params={'reason':'Недостача','matchesOnly':'true'})
            book=load_workbook(io.BytesIO(xlsx.content),read_only=True);assert book.worksheets[0].max_row==302;assert 'Сведения' in book.sheetnames;book.close()
            assert manager.get(url,params={'targetSite':'s2','targetDate':target[1],'targetDocument':target[2]}).status_code==404
            for who in ('inspector','viewer'):
                with TestClient(app,base_url=origin,headers={'Origin':origin}) as client:
                    a=accounts[who];client.post('/api/login',json={'username':who,'password':a['password']})
                    assert client.get(url).status_code==(200 if who=='inspector' else 403)
            # Manual and multi-date Excel without an entered quarter, then late recovery correction.
            overview_before=manager.get('/api/writeoff-statements-overview?year=2026').json()
            header={'siteId':'s1','date':'2026-12-11','document':'ДЕМО · Ручная ведомость'}
            created=manager.post('/api/writeoff-statements',json={'operationId':uuid4().hex,'header':header,'rows':[line()]});assert created.status_code==200,created.text
            manual=created.json()['id'];current=manager.get('/api/writeoff-statements/'+manual).json();assert current['reportPeriods']==['2026-Q4']
            with patch('server.writeoff_statements.now',return_value='2027-02-03T12:00:00+00:00'):
                edited=manager.post('/api/writeoff-statements/'+manual,json={'operationId':uuid4().hex,'expectedRevision':current['revision'],'header':header,'rows':[{'recordId':current['rows'][0]['id'],'reimbursed':'12.12'}]})
            assert edited.status_code==200,edited.text
            late=manager.get('/api/writeoff-statements/'+manual).json()
            assert late['reportPeriods']==['2026-Q4'] and late['rows'][0]['recordedAt'].startswith('2027-')
            overview_after=manager.get('/api/writeoff-statements-overview?year=2026').json()
            assert Decimal(overview_after['metrics']['reimbursed']['value'])-Decimal(overview_before['metrics']['reimbursed']['value'])==Decimal('12.12')
            payload=workbook([source(sourceId='DEMO-Q1',date='2026-01-12',site='ДЕМО · Склад Север',document='ДЕМО · Excel Q1'),source(sourceId='DEMO-Q3',date='2026-08-12',site='ДЕМО · Склад Север',document='ДЕМО · Excel Q3')])
            def wait(ident):
                for _ in range(800):
                    j=manager.get('/api/decision-imports/'+ident).json()
                    if j['status'] not in ('inspecting','checking','committing'):return j
                    time.sleep(.025)
                raise AssertionError('Import timeout')
            job=manager.post('/api/decision-imports',content=payload,headers={'X-KSU-Filename':'DEMO-MULTIDATE.xlsx'}).json()['id'];wait(job)
            preview=manager.post('/api/decision-imports/'+job+'/preview',json={'siteAliases':{'ДЕМО · Склад Север':'s1'},'aliasesConfirmed':True});assert preview.status_code==200
            j=wait(job);assert j['status']=='ready',j
            manager.post('/api/decision-imports/'+job+'/commit');assert wait(job)['status']=='done'
            for day,doc,period in [('2026-01-12','ДЕМО · Excel Q1','2026-Q1'),('2026-08-12','ДЕМО · Excel Q3','2026-Q3')]:
                item=manager.get('/api/writeoff-statements/'+statement_key('s1',day,doc)).json();assert item['reportPeriods']==[period]
            current_sources=originals()
            assert all(current_sources[ident]==data for ident,data in frozen.items())
            report['calendar_and_full_statement']={'passed':True,'original_records_unchanged':len(frozen),'legacy_period':2021,'effective_year':2026}
        server=uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=int(origin.rsplit(':',1)[1]),access_log=False,log_level='error'));thread=threading.Thread(target=server.run,daemon=True);thread.start()
        for _ in range(100):
            if server.started:break
            time.sleep(.1)
        try:
            with sync_playwright() as pw:
                browser=pw.chromium.launch();page=browser.new_page(viewport={'width':1366,'height':768})
                page.goto(origin);page.locator('input[name=username]').fill('manager');page.locator('input[name=password]').fill(accounts['manager']['password']);page.locator('button[type=submit]').click()
                page.locator('[data-nav=reports]').click();expect(page.locator('.ws-ledger-row')).not_to_have_count(0,timeout=30000)
                page.locator('[data-ws-tab=graphs]').click()
                report['chart_titles'] = {}
                for group in ('sites','tools','reasons'):
                    page.locator('[data-ws-group="'+group+'"]').click();expect(page.locator('[data-ws-chart]')).to_have_count(4)
                    report['chart_titles'][group] = check_chart_titles(page, group)
                    assert page.locator('[data-ws-axis=categories]').count()==(1 if group=='reasons' else 4)
                    assert page.locator('[data-ws-kind=line]').count()==(3 if group=='reasons' else 0)
                    assert page.locator('[data-ws-legend=bottom]').count()==4
                    assert page.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
                    page.screenshot(path=str(out/('graphs-'+group+'.png')),full_page=True)
                page.locator('[data-ws-filter=graphYear]').select_option('2025')
                expect(page.locator('[data-ws-filter=graphYear]')).to_have_value('2025')
                page.locator('[data-wo-action=clear]').click()
                expect(page.locator('[data-ws-filter=graphYear]')).to_have_value('2026',timeout=20000)
                page.locator('[data-ws-values]').uncheck();expect(page.locator('.ws-svg-value')).to_have_count(0);page.locator('[data-ws-values]').check()
                page.set_viewport_size({'width':390,'height':844});assert page.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
                page.screenshot(path=str(out/'graphs-mobile.png'),full_page=True)
                page.set_viewport_size({'width':1366,'height':768});page.locator('[data-ws-tab=register]').click()
                page.locator('#ws-filters summary').click()
                with page.expect_response(lambda r:'/api/writeoff-statements?' in r.url and 'reason=' in r.url):
                    page.locator('[data-ws-filter=reason]').select_option('Недостача')
                page.locator('[data-ws-filter=act]').fill(target[2]);page.locator('#ws-filters').evaluate('(e)=>e.requestSubmit()')
                expect(page.locator('button[data-ws-open="'+key+'"]')).to_be_visible(timeout=20000)
                open_requests=[]
                listener=lambda request:open_requests.append(urlsplit(request.url).path)
                page.on('request',listener)
                opened=time.perf_counter()
                page.locator('button[data-ws-open="'+key+'"]').click();expect(page.locator('.ws-position-table')).to_be_visible(timeout=10000)
                visible=time.perf_counter()-opened;page.remove_listener('request',listener)
                assert '/api/writeoff-statements' not in open_requests
                timing=page.evaluate("""key=>{const r=performance.getEntriesByType('resource').filter(e=>e.name.includes('/api/writeoff-statements/'+key+'?')).at(-1);return r?{httpMs:r.duration,ttfbIncludingServerMs:r.responseStart-r.requestStart,transferMs:r.responseEnd-r.responseStart,renderUpperBoundMs:performance.now()-r.responseEnd}:null}""",key)
                report['browser_open']={'visible_seconds':visible,'resource_timing':timing,'register_or_graph_aggregation_requested':False}
                print('BROWSER_OPEN '+json.dumps(report['browser_open']),flush=True)
                expect(page.locator('[data-ws-matches]')).to_have_count(0)
                assert len(set(page.locator('.ws-position-table tbody tr.ws-position-open td:first-child small').all_text_contents()))>1
                page.screenshot(path=str(out/'statement-full.png'),full_page=True)
                page.locator('[data-wo-action=back]').click();expect(page.locator('[data-ws-filter=reason]')).to_have_value('Недостача')
                page.locator('[data-nav=sites]').click();page.locator('[data-action=site-detail][data-id=s1]').first.click()
                expect(page.locator('#ws-register')).to_be_visible(timeout=20000)
                page.locator('[data-ws-tab=graphs]').click();page.locator('[data-ws-group=sites]').click()
                expect(page.locator('[data-ws-chart]')).to_have_count(4,timeout=20000)
                assert page.locator('[data-ws-chart]').first.locator('[data-ws-category]').count()==1
                for group in CHART_TITLES:
                    page.locator(f'[data-ws-group="{group}"]').click()
                    check_chart_titles(page, group)
                browser.close()
        finally:server.should_exit=True;thread.join(timeout=10)
        report['passed']=True;(out/'report.json').write_text(json.dumps(report,indent=2))
        print('PASS: periods, immutable facts, complete export, scoped detail, all 12 Excel graphs, 1366/390 UI',flush=True)
        for path in out.glob('*.png'):print('SYNTHETIC_SCREENSHOT '+path.name+' '+base64.b64encode(path.read_bytes()).decode(),flush=True)
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--output',required=True);run(p.parse_args().output)
