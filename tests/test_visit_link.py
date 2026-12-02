"""Issue45: synthetic API authorization, immutable history, retries and races."""
from concurrent.futures import ThreadPoolExecutor
import json
from unittest.mock import patch
from uuid import uuid4
import unittest

from fastapi.testclient import TestClient
from tests import test_visits
from tests import test_api


class VisitLinks(unittest.TestCase):
    setUp = test_visits.Visits.setUp
    tearDown = test_visits.Visits.tearDown
    client = test_visits.Visits.client
    state = test_visits.Visits.state
    change = test_visits.Visits.change
    visit = test_visits.Visits.visit
    edit = test_visits.Visits.edit
    history = test_visits.Visits.history
    inspection = test_visits.Visits.inspection
    photo = test_api.API.photo

    def act(self, ident='act', client=None, **values):
        item=self.inspection(ident);item['data'].update(values)
        response=(client or self.inspector).post('/api/changes',json={'mutationId':uuid4().hex,'changes':[item]})
        self.assertEqual(response.status_code,200,response.text)
        return next(x for x in response.json()['inspections'] if x['id']==ident)

    def body(self, visit, act, mutation=None):
        return {'mutationId':mutation or uuid4().hex,'expectedVersion':visit['version'],
                'inspectionId':act['id'],'expectedInspectionVersion':act['version']}

    def link(self, visit, act, client=None, body=None):
        return (client or self.manager).post('/api/visits/'+visit['id']+'/link-inspection',
                                             json=body or self.body(visit,act))

    def candidates(self, visit, client=None):
        return (client or self.manager).get('/api/visits/'+visit['id']+'/inspection-candidates')

    def test_existing_act_links_once_with_audit_and_unchanged_history(self):
        visit=self.visit();act=self.act()
        before=self.state()
        with self.app.state.db.connect() as con:
            untouched=[tuple(r) for r in con.execute("select * from records where collection!='visits' order by collection,id")]
            history=[tuple(r) for r in con.execute('select * from audit order by seq')]
        body=self.body(visit,act);first=self.link(visit,act,body=body)
        self.assertEqual(first.status_code,200,first.text);self.assertTrue(first.json()['committed'])
        self.assertEqual(self.link(visit,act,body=body).json(),first.json())
        self.assertEqual(self.link(visit,act).status_code,409)
        after=self.state();completed=after['visits'][0]
        self.assertEqual((completed['status'],completed['inspectionId'],completed['version']),('completed',act['id'],2))
        self.assertEqual(after['inspections'],before['inspections'])
        self.assertEqual(after['findings'],before['findings'])
        with self.app.state.db.connect() as con:
            self.assertEqual(untouched,[tuple(r) for r in con.execute("select * from records where collection!='visits' order by collection,id")])
            new_history=[tuple(r) for r in con.execute('select * from audit order by seq')]
        self.assertEqual(new_history[:-1],history)
        event=self.history()[0]
        self.assertEqual(event['actor_id'],'manager')
        self.assertEqual(event['after']['inspectionId'],act['id'])
        self.assertIsNone(event['before']['inspectionId'])
        self.assertEqual(event['at'],first.json()['linkedAt'])
        self.assertEqual(self.manager.get('/api/receipts/'+body['mutationId']).json(),first.json())
        body['inspectionId']='other'
        self.assertEqual(self.link(visit,act,body=body).status_code,409)

    def test_manager_only_csrf_identity_and_no_access_to_missing_resources(self):
        visit=self.visit();act=self.act()
        for client in (self.inspector,):
            self.assertEqual(self.candidates(visit,client).status_code,403)
            self.assertEqual(self.link(visit,act,client).status_code,403)
        with self.app.state.db.connect() as con:
            con.execute("insert into users values('viewer','viewer','ДЕМО viewer','viewer',?,1)",(self.app.state.db.user('inspector')['password'],))
            con.execute("insert into user_sites values('viewer','s1')")
        with self.client('viewer',test_api.INSPECTOR_PASSWORD) as viewer:
            self.assertEqual(self.candidates(visit,viewer).status_code,403)
            self.assertEqual(self.link(visit,act,viewer).status_code,403)
        with TestClient(self.app,headers={'Origin':test_api.ORIGIN}) as anonymous:
            self.assertEqual(self.candidates(visit,anonymous).status_code,401)
            self.assertEqual(self.link(visit,act,anonymous).status_code,401)
        self.assertEqual(self.manager.post('/api/visits/visit/link-inspection',json=self.body(visit,act),headers={'X-CSRF-Token':'bad'}).status_code,403)
        self.assertEqual(self.manager.post('/api/visits/visit/link-inspection',json=self.body(visit,act),headers={'X-KSU-Expected-User':'inspector'}).status_code,403)
        self.assertEqual(self.candidates({**visit,'id':'missing'}).status_code,404)
        self.assertEqual(self.link(visit,{**act,'id':'missing'}).status_code,404)
        self.assertEqual(self.state()['visits'][0]['status'],'planned')

    def test_wrong_site_author_date_and_versions_do_not_mutate_plan(self):
        visit=self.visit()
        for values,client in [({'siteId':'s2'},None),({},self.manager),({'date':'2026-11-05'},None)]:
            act=self.act(uuid4().hex,client,**values)
            self.assertEqual(self.link(visit,act).status_code,422)
        act=self.act()
        for field in ('expectedVersion','expectedInspectionVersion'):
            body=self.body(visit,act);body[field]+=1
            self.assertEqual(self.link(visit,act,body=body).status_code,409)
        self.assertEqual(len(self.history()),1)
        self.assertEqual(self.state()['visits'][0]['status'],'planned')

    def test_date_correction_must_be_separate_explicit_versioned_edit(self):
        visit=self.visit();act=self.act(date='2026-11-05')
        result=self.candidates(visit).json()
        self.assertEqual(result['candidates'],[])
        self.assertEqual(result['otherDates'][0]['id'],act['id'])
        self.assertTrue(result['reasons'])
        self.assertEqual(self.link(visit,act).status_code,422)
        moved=self.edit(visit,self.manager,date='2026-11-05').json()['visits'][0]
        self.assertEqual(self.link(moved,act).status_code,200)
        events=self.history()
        self.assertEqual(len(events),3)
        self.assertEqual(events[1]['after']['date'],'2026-11-05')
        self.assertIsNone(events[1]['after']['inspectionId'])
        self.assertEqual(self.state()['inspections'][0],act)

    def test_candidate_choice_is_explicit_and_previously_linked_act_is_excluded(self):
        visit=self.visit();a=self.act('a');b=self.act('b')
        result=self.candidates(visit).json()
        self.assertEqual({i['id'] for i in result['candidates']},{'a','b'})
        self.assertEqual(self.state()['visits'][0]['status'],'planned')
        self.assertEqual(self.link(visit,a).status_code,200)
        other=self.visit(ident='other')
        self.assertEqual([i['id'] for i in self.candidates(other).json()['candidates']],['b'])
        self.assertEqual(self.link(other,a).status_code,409)

    def test_cancelled_and_completed_visits_cannot_be_relinked(self):
        visit=self.visit();act=self.act()
        cancelled=self.edit(visit,self.manager,status='cancelled',cancellationReason='ДЕМО отмена').json()['visits'][0]
        self.assertEqual(self.candidates(cancelled).status_code,409)
        self.assertEqual(self.link(cancelled,act).status_code,409)
        visit=self.visit(ident='second');self.assertEqual(self.link(visit,act).status_code,200)
        completed=next(v for v in self.state()['visits'] if v['id']=='second')
        self.assertEqual(self.link(completed,act).status_code,409)
        self.assertEqual(self.edit(completed,self.manager,date='2026-11-10').status_code,403)

    def test_generic_changes_cannot_bypass_dedicated_link_validation(self):
        visit=self.visit();act=self.act()
        for client in (self.manager,self.inspector):
            self.assertEqual(self.edit(visit,client,status='completed',inspectionId=act['id']).status_code,403)
        self.assertEqual(len(self.history()),1)

    def test_concurrent_visits_cannot_claim_same_inspection(self):
        a=self.visit(ident='a');b=self.visit(ident='b');act=self.act()
        with ThreadPoolExecutor(max_workers=2) as pool:
            codes=list(pool.map(lambda v:self.link(v,act).status_code,[a,b]))
        self.assertEqual(sorted(codes),[200,409])
        self.assertEqual(sum(v['status']=='completed' for v in self.state()['visits']),1)

    def test_concurrent_inspections_cannot_overwrite_one_visit(self):
        visit=self.visit();a=self.act('a');b=self.act('b')
        with ThreadPoolExecutor(max_workers=2) as pool:
            codes=list(pool.map(lambda act:self.link(visit,act).status_code,[a,b]))
        self.assertEqual(sorted(codes),[200,409])
        self.assertEqual(len(self.history()),2)

    def test_double_click_same_request_is_idempotent(self):
        visit=self.visit();act=self.act();body=self.body(visit,act)
        with ThreadPoolExecutor(max_workers=2) as pool:
            replies=list(pool.map(lambda _:self.link(visit,act,body=body),range(2)))
        self.assertEqual([r.status_code for r in replies],[200,200])
        self.assertEqual(replies[0].json(),replies[1].json())
        self.assertEqual(len(self.history()),2)

    def test_receipt_failure_rolls_back_visit_and_audit(self):
        visit=self.visit();act=self.act()
        with patch('server.visit_link.store_receipt',side_effect=RuntimeError('synthetic receipt error')):
            with self.assertRaises(RuntimeError):self.link(visit,act)
        self.assertEqual(self.state()['visits'][0]['status'],'planned')
        self.assertEqual(len(self.history()),1)

    def test_changed_or_extra_payload_cannot_modify_inspection_or_plan(self):
        visit=self.visit();act=self.act()
        for field,value in [('date','2026-11-10'),('status','completed'),('changes',[])]:
            body=self.body(visit,act);body[field]=value
            self.assertEqual(self.link(visit,act,body=body).status_code,422)
        self.assertEqual(self.state()['inspections'][0],act)
        self.assertEqual(len(self.history()),1)

    def test_historical_visit_display_name_and_requisites_are_preserved(self):
        visit=self.visit();act=self.act()
        with self.app.state.db.connect() as con:
            con.execute("update users set name='ДЕМО · Новое имя' where id='inspector'")
        self.assertEqual(self.link(visit,act).status_code,200)
        after=self.state()['visits'][0]
        for key in ('siteId','date','kind','assignedTo','assignee','goal','createdBy','createdAt'):
            self.assertEqual(after[key],visit[key],key)

    def test_plan_edit_racing_link_cannot_be_silently_overwritten(self):
        visit=self.visit();act=self.act()
        with ThreadPoolExecutor(max_workers=2) as pool:
            linked=pool.submit(lambda:self.link(visit,act).status_code)
            edited=pool.submit(lambda:self.edit(visit,self.manager,date='2026-11-05').status_code)
            codes=(linked.result(),edited.result())
        self.assertIn(codes,[(200,403),(409,200)])
        after=self.state()['visits'][0]
        self.assertEqual((after['status'],after['date']),
                         ('completed','2026-11-04') if codes[0]==200 else ('planned','2026-11-05'))

    def test_other_operation_receipt_id_cannot_be_reused_for_link(self):
        visit=self.visit();act=self.act()
        with self.app.state.db.connect() as con:
            mutation=con.execute("select id from operation_receipts where user_id='manager'").fetchone()
        if mutation is None:
            self.change(self.manager,'questions',{'section':'ДЕМО','title':'ДЕМО новая операция'},'other-operation')
            with self.app.state.db.connect() as con:
                mutation=con.execute("select id from operation_receipts where user_id='manager'").fetchone()
        self.assertEqual(self.link(visit,act,body=self.body(visit,act,mutation[0])).status_code,409)
        self.assertEqual(len(self.history()),1)
