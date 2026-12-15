"""Focused synthetic register/manual/version/import contracts; no private books."""
from concurrent.futures import ThreadPoolExecutor
import csv
import io
import json
import os
import time
import unittest
from unittest.mock import patch
from uuid import uuid4
from openpyxl import Workbook, load_workbook
from tests import test_api
from server.decision_import import FIELDS
from server.statement_domain import statement_key

def line(**values):
    return {'decisionType':'Списание','toolType':'ДЕМО · Дрель','quantity':'2','cost':'70',
                'residual':'30','reason':'Недостача','reimbursable':'9','reimbursed':'11',**values}

def workbook(rows):
    book=Workbook();sheet=book.active;sheet.title='Ввод_списаний';sheet.append(list(FIELDS.values()))
    for r in rows:sheet.append([r.get(f) for f in FIELDS])
    out=io.BytesIO();book.save(out);return out.getvalue()

def source(**values):
    row={'sourceId':'synthetic-row-a','date':'2031-04-03','site':'ДЕМО · Север','document':'ДЕМО · Акт-A',**line()}
    row.update(values);return row

class Statements(unittest.TestCase):
    client=test_api.API.client
    state=test_api.API.state
    def setUp(self):
        self.flags=patch.dict(os.environ,{'KSU_WRITEOFF_ANALYTICS_ENABLED':'on'});self.flags.start()
        test_api.API.setUp(self)
    def tearDown(self):
        self.app.state.import_jobs.close()
        test_api.API.tearDown(self);self.flags.stop()
    def header(self,**values):
        return {'siteId':'s1','date':'2031-04-03','document':'ДЕМО · Акт-A','reportPeriod':'2031-Q2',**values}
    def create(self,rows=None,header=None):
        body={'operationId':uuid4().hex,'header':header or self.header(),'rows':rows or [line()]}
        r=self.manager.post('/api/writeoff-statements',json=body)
        self.assertEqual(r.status_code,200,r.text);return r.json()['id'],body
    def detail(self,key,**query):
        r=self.manager.get('/api/writeoff-statements/'+key,params=query);self.assertEqual(r.status_code,200,r.text);return r.json()
    def edit(self,key,data,**extra):
        d=self.detail(key);body={'operationId':uuid4().hex,'expectedRevision':d['revision'],
          'header':{k:d[k] for k in ('siteId','date','document')},'rows':[{**data,'recordId':d['rows'][0]['id']}],**extra}
        body['header'].setdefault('reportPeriod',d['rows'][0]['reportPeriod'])
        r=self.manager.post('/api/writeoff-statements/'+key,json=body)
        self.assertEqual(r.status_code,200,r.text);return body
    def wait(self,ident):
        for _ in range(600):
            r=self.manager.get('/api/decision-imports/'+ident);self.assertEqual(r.status_code,200,r.text)
            j=r.json()
            if j['status'] not in ('inspecting','checking','committing'):return j
            time.sleep(.025)
        self.fail('Synthetic import deadline')
    def upload(self,rows,period='2031-Q2'):
        r=self.manager.post('/api/decision-imports',content=rows if isinstance(rows,bytes) else workbook(rows),headers={'X-KSU-Filename':'SYNTHETIC.xlsx'})
        self.assertEqual(r.status_code,200,r.text);ident=r.json()['id'];self.wait(ident)
        r=self.manager.post('/api/decision-imports/'+ident+'/preview',json={
            'reportPeriod':period,'siteAliases':{'ДЕМО · Север':'s1','ДЕМО · Юг':'s2'},'aliasesConfirmed':True})
        self.assertEqual(r.status_code,200,r.text);j=self.wait(ident);self.assertEqual(j['status'],'ready',j.get('message'))
        return ident,j
    def commit(self,ident):
        r=self.manager.post('/api/decision-imports/'+ident+'/commit');self.assertEqual(r.status_code,200,r.text)
        j=self.wait(ident);self.assertEqual(j['status'],'done',j.get('message'));return j
    def register(self,client=None,**query):
        r=(client or self.manager).get('/api/writeoff-statements',params=query);self.assertEqual(r.status_code,200,r.text);return r.json()

    def test_manual_empty_register_edit_partial_atomicity_replay_and_conflict(self):
        before=self.state();key,body=self.create()
        self.assertEqual(self.state()['inventories'],before['inventories'])
        self.assertEqual(self.register()['statementCount'],1)
        self.assertEqual(self.register(site='s1')['rows'],self.register()['rows'])
        replay=self.manager.post('/api/writeoff-statements',json=body);self.assertTrue(replay.json()['duplicate'])
        old=self.detail(key);edit=self.edit(key,{'reimbursed':'13,00'})
        self.assertEqual(self.detail(key)['metrics']['reimbursed']['value'],'13.00')
        self.assertTrue(self.manager.post('/api/writeoff-statements/'+key,json=edit).json()['duplicate'])
        edit['operationId']=uuid4().hex
        self.assertEqual(self.manager.post('/api/writeoff-statements/'+key,json=edit).status_code,409)
        fail={'operationId':uuid4().hex,'header':self.header(document='ДЕМО · Invalid'),'rows':[line(),{'toolType':''}]}
        self.assertEqual(self.manager.post('/api/writeoff-statements',json=fail).status_code,422)
        self.assertEqual(self.register()['total'],1)
        history=self.manager.get('/api/writeoff-statements/'+key+'/history').json()['rows']
        self.assertTrue(any(v['summary'].get('changes') for v in history))
        self.assertEqual(self.manager.post('/api/writeoff-statements',json={**body,'operationId':uuid4().hex}).status_code,409)
        self.assertEqual(self.inspector.post('/api/writeoff-statements',json={**body,'operationId':uuid4().hex}).status_code,403)
        self.assertEqual(self.register(self.inspector)['total'],1)
        self.assertEqual(self.manager.post('/api/writeoff-statements',json=body,headers={'X-CSRF-Token':'wrong'}).status_code,403)
        self.assertEqual(self.manager.delete('/api/writeoff-statements/'+key).status_code,405)

    def test_same_day_different_act_same_number_other_date_and_all_page_exports(self):
        for header in [self.header(),self.header(document='ДЕМО · Акт-B'),self.header(date='2031-04-04'),
                       self.header(siteId='s2'),self.header(document='ДЕМО · Other',reportPeriod='2031-Q3')]:
            self.create(header=header)
        d=self.register(limit=2);self.assertEqual((d['total'],len(d['rows'])),(5,2))
        for ext in ('csv','xlsx'):
            r=self.manager.get('/api/writeoff-statements/export.'+ext,params={'limit':2});self.assertEqual(r.status_code,200)
            if ext=='csv':table=list(csv.reader(io.StringIO(r.content.decode('utf-8-sig')),delimiter=';'));self.assertEqual(len(table),6)
            else:
                book=load_workbook(io.BytesIO(r.content),read_only=True);self.assertEqual(book.worksheets[0].max_row,7);book.close()

    def test_position_filter_has_complete_statement_totals_graphs_only_matches(self):
        key,_=self.create(rows=[line(),line(toolType='ДЕМО · Пила',cost='20',residual='8')])
        d=self.register(toolType='ДЕМО · Дрель')
        self.assertEqual(d['rows'][0]['matchingRows'],1)
        self.assertEqual(d['rows'][0]['metrics']['cost']['value'],'90')
        self.assertEqual(d['graphMetrics']['cost']['value'],'70')
        self.assertEqual(self.detail(key,toolType='ДЕМО · Дрель')['totalRows'],2)
        self.assertEqual(self.detail(key,toolType='ДЕМО · Дрель',matchesOnly='true')['totalRows'],1)

    def test_manual_then_excel_unchanged_changed_new_and_same_file_preserve_manual(self):
        key,_=self.create()
        file=workbook([source()]);ident,j=self.upload(file)
        self.assertEqual(j['statementPlan']['counts'].get('unchanged'),1)
        self.commit(ident);self.assertEqual(self.detail(key)['totalRows'],1)
        self.edit(key,{'reimbursed':'17'})
        ident,j=self.upload(file);self.commit(ident)
        self.assertEqual(self.detail(key)['metrics']['reimbursed']['value'],'17')
        ident,j=self.upload([source(reimbursed='19'),source(sourceId='synthetic-new',toolType='ДЕМО · Рулетка',quantity='0',cost='0',residual='0')])
        self.assertTrue(j['statementPlan']['confirmationRequired'])
        # Explicit keep of the manual correction, while adding a genuinely new line.
        r=self.manager.post('/api/decision-imports/'+ident+'/statement-confirm',json={'token':j['statementPlan']['token']})
        self.assertEqual(r.status_code,200,r.text);self.assertEqual(self.wait(ident)['status'],'done')
        d=self.detail(key);self.assertEqual(d['totalRows'],2);self.assertEqual(d['metrics']['reimbursed']['value'],'28')

    def test_new_file_replacement_does_not_retire_neighbour_act_in_legacy_document(self):
        ident,_=self.upload([source(document='ДЕМО · Shared',date='2031-04-03'),
                               source(sourceId='synthetic-b',document='ДЕМО · Shared',date='2031-04-04',cost='23')])
        self.commit(ident)
        a=statement_key('s1','2031-04-03','ДЕМО · Shared');b=statement_key('s1','2031-04-04','ДЕМО · Shared')
        before=self.detail(b)
        ident,j=self.upload([source(document='ДЕМО · Shared',date='2031-04-03',cost='79')])
        r=self.manager.post('/api/decision-imports/'+ident+'/statement-confirm',json={'token':j['statementPlan']['token']})
        self.assertEqual(r.status_code,200,r.text);self.assertEqual(self.wait(ident)['status'],'done')
        self.assertEqual(self.detail(a)['metrics']['cost']['value'],'79')
        self.assertEqual(self.detail(b)['rows'],before['rows'])

    def test_overview_uses_inventory_year_and_shortage_only(self):
        self.create(rows=[line(),line(reason='Износ',cost='20',residual='8')])
        r=self.manager.get('/api/writeoff-statements-overview',params={'year':2031});self.assertEqual(r.status_code,200)
        d=r.json();self.assertEqual(d['metrics']['reimbursed']['value'],'22')
        self.assertEqual(d['shortage']['cost']['value'],'70')
        self.assertEqual(d['shortage']['residual']['value'],'30')

    def test_equal_real_rows_remain_distinct_and_ambiguous_blank_ids_require_mapping(self):
        ident,_=self.upload([source(sourceId='synthetic-equal-a'),source(sourceId='synthetic-equal-b')])
        self.commit(ident)
        key=statement_key('s1','2031-04-03','ДЕМО · Акт-A')
        self.assertEqual(self.detail(key)['totalRows'],2)
        # New source without IDs must not silently collapse either real position.
        ident,job=self.upload([source(sourceId=None),source(sourceId=None)])
        self.assertFalse(job['statementPlan']['ready'])
        self.assertEqual(self.manager.post('/api/decision-imports/'+ident+'/statement-confirm',
            json={'token':job['statementPlan']['token']}).status_code,409)
        self.assertEqual(self.detail(key)['totalRows'],2)
        old=self.detail(key)['rows']
        comparison=self.manager.get('/api/decision-imports/'+ident+'/statement-comparison').json()['rows']
        choices={str(p['row']):{'action':'keep','oldId':old[i]['id']} for i,p in enumerate(comparison)}
        r=self.manager.post('/api/decision-imports/'+ident+'/statement-compare',json={'choices':choices})
        self.assertEqual(r.status_code,200,r.text);job=self.wait(ident)
        self.assertTrue(job['statementPlan']['ready'])
        r=self.manager.post('/api/decision-imports/'+ident+'/statement-confirm',json={'token':job['statementPlan']['token']})
        self.assertEqual(r.status_code,200,r.text);self.assertEqual(self.wait(ident)['status'],'done')
        self.assertEqual(self.detail(key)['totalRows'],2)

    def test_conflicting_report_quarters_remain_one_statement_and_surface_review(self):
        key,_=self.create(rows=[line(),line(toolType='ДЕМО · Пила')])
        before=self.detail(key)
        self.edit(key,{'comment':'ДЕМО · Уточнение периода'},
                  header=self.header(reportPeriod='2031-Q3'))
        after=self.detail(key)
        self.assertEqual(after['reportPeriods'],['2031-Q2','2031-Q3'])
        self.assertTrue(after['periodMismatch'])
        self.assertEqual(self.register()['total'],1)
        self.assertEqual(after['metrics']['cost']['value'],before['metrics']['cost']['value'])
