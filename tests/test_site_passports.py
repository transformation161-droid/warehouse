"""Release2 passports: API authority, legacy data, audits, versions and archive semantics."""
from concurrent.futures import ThreadPoolExecutor
import json
import sqlite3
import unittest
from uuid import uuid4
from tests.test_api import API,MANAGER_PASSWORD,INSPECTOR_PASSWORD
from server.database import password_hash


class Passports(unittest.TestCase):
    setUp=API.setUp
    tearDown=API.tearDown
    client=API.client
    state=API.state
    change=API.change
    photo=API.photo

    def passport(self,**extra):
        return {'name':'ДЕМО · Новый объект '+uuid4().hex[:8],'code':'DEMO-NEW',
                'storekeeper':'ДЕМО · Анна Кладовщик','pm':'ДЕМО · Иван РП',**extra}

    def admin(self,query,params=()):
        with sqlite3.connect(self.app.state.db.path) as con:
            con.create_function('actor_id',0,lambda:'manager')
            con.create_function('actor_role',0,lambda:'manager')
            con.execute(query,params)

    def test_both_roles_create_and_inspector_sees_every_site_without_assignments(self):
        self.admin("delete from user_sites where user_id='inspector'")
        self.assertEqual(len(self.state(self.inspector)['sites']),12)
        for client in (self.manager,self.inspector):
            r=self.change(client,'sites',self.passport(),ident='new-'+uuid4().hex)
            self.assertEqual(r.status_code,200,r.text)
        self.assertEqual(len(self.state(self.inspector)['sites']),14)
        with sqlite3.connect(self.app.state.db.path) as con:
            self.assertEqual(con.execute("select count(*) from user_sites where user_id='inspector'").fetchone()[0],0)

    def test_all_fields_contacts_phones_comment_persist_and_cross_author_edit(self):
        p=self.passport(address='ДЕМО · Улица 1',storekeeperPhone='+7 (000) 111-22-33',pmPhone='+7 000 444',
            contacts=[{'position':'Прораб','name':'ДЕМО · Первый','phone':'+7 000 555','note':'Склад'},
                      {'position':'Прораб','name':'ДЕМО · Второй','phone':'','note':''}],comment='ДЕМО · Отдельный\nкомментарий')
        self.assertEqual(self.change(self.manager,'sites',p,'passport').status_code,200)
        p['contacts'][0]['note']='Обновлено';p['contacts'].pop()
        self.assertEqual(self.change(self.inspector,'sites',p,'passport',1).status_code,200)
        found=next(s for s in self.state(self.inspector)['sites'] if s['id']=='passport')
        for k,v in p.items():self.assertEqual(found[k],v,k)
        history=self.inspector.get('/api/history?collection=sites&record_id=passport')
        self.assertEqual(history.status_code,200,history.text)
        rows=history.json();self.assertEqual(len(rows),2)
        self.assertEqual(rows[0]['before']['contacts'][0]['note'],'Склад')
        self.assertEqual(rows[0]['after']['contacts'],p['contacts'])
        self.assertEqual(rows[0]['actor_id'],'inspector')

    def test_required_fields_and_unknown_privilege_fields(self):
        for role in (self.manager,self.inspector):
            for key in ('name','code','storekeeper','pm'):
                p=self.passport();p[key]='   '
                self.assertEqual(self.change(role,'sites',p).status_code,422,key)
            for key,value in [('role','manager'),('user_sites',['inspector']),('siteId','s1'),('contacts',[{'name':''}]),('isArchived','false')]:
                self.assertEqual(self.change(role,'sites',self.passport(**{key:value})).status_code,422,key)

    def test_legacy_incomplete_can_archive_but_passport_edit_requires_fields(self):
        # Existing JSON with no new fields is read without a backfill.
        with sqlite3.connect(self.app.state.db.path) as con:
            con.execute('drop trigger site_passport_update')
        self.admin("update records set data=?,version=version+1 where collection='sites' and id='s1'",
                   (json.dumps({'name':'ДЕМО · Старый','code':'','storekeeper':'','pm':''}),))
        from server.database import Database
        Database(self.app.state.db.path)  # Reinstate guards before exercising the legacy transition.
        legacy=next(s for s in self.state()['sites'] if s['id']=='s1')
        self.assertEqual(self.change(self.inspector,'sites',{'isArchived':True},'s1',legacy['version']).status_code,200)
        current=next(s for s in self.state()['sites'] if s['id']=='s1')
        self.assertTrue(current['isArchived'])
        self.assertEqual(self.change(self.inspector,'sites',{'name':'ДЕМО · Изменён'},'s1',current['version']).status_code,422)
        self.assertEqual(self.change(self.manager,'sites',{'isArchived':False},'s1',current['version']).status_code,200)

    def test_optimistic_conflict_has_one_winner_and_history_is_complete(self):
        p=self.passport();self.assertEqual(self.change(self.manager,'sites',p,'race').status_code,200)
        def save(client):
            return self.change(client,'sites',{**p,'comment':client.headers.get('X-CSRF-Token')},'race',1).status_code
        with ThreadPoolExecutor(2) as pool:
            codes=list(pool.map(save,[self.manager,self.inspector]))
        self.assertEqual(sorted(codes),[200,409])
        self.assertEqual(len(self.manager.get('/api/history?collection=sites&record_id=race').json()),2)

    def test_archive_preserves_related_records_and_old_visit_completion(self):
        self.assertEqual(self.change(self.inspector,'findings',{'siteId':'s1','title':'ДЕМО · Открыто'},'open').status_code,200)
        v={'siteId':'s1','date':'2026-12-03','assignedTo':'inspector'}
        self.assertEqual(self.change(self.manager,'visits',v,'planned').status_code,200)
        old=self.state()
        self.assertEqual(self.change(self.inspector,'sites',{'isArchived':True},'s1',1).status_code,200)
        new=self.state()
        for collection in ('findings','inspections','visits','inventories','inventoryLines'):
            self.assertEqual(old[collection],new[collection],collection)
        self.assertEqual(self.change(self.manager,'visits',v,'new-visit').status_code,409)
        self.assertEqual(self.change(self.inspector,'visits',{**v,'status':'cancelled','cancellationReason':'ДЕМО · Отмена'},'planned',1).status_code,200)
        self.assertEqual(self.change(self.inspector,'sites',{'isArchived':False},'s1',2).status_code,200)

    def test_viewer_scope_privacy_and_every_site_write_denied(self):
        self.admin('insert into users values(?,?,?,?,?,1)',('viewer','viewer','ДЕМО · Viewer','viewer',password_hash('synthetic viewer password')))
        self.admin("insert into user_sites values('viewer','s1')")
        from unittest.mock import patch
        with patch.dict('os.environ',{'KSU_VIEWER_ACCESS':'enabled'}):
            viewer=self.client('viewer','synthetic viewer password')
            try:
                self.assertEqual(self.change(self.manager,'sites',self.passport(name='ДЕМО · Только s1',storekeeper='PRIVATE-NAME',comment='PRIVATE-COMMENT'),'s1',1).status_code,200)
                state=viewer.get('/api/state')
                self.assertEqual([s['id'] for s in state.json()['sites']],['s1'])
                self.assertNotIn('PRIVATE-',state.text)
                self.assertEqual(viewer.get('/api/history?collection=sites&record_id=s1').status_code,403)
                for data in (self.passport(),{'isArchived':True}):
                    self.assertEqual(self.change(viewer,'sites',data,'s1',2).status_code,403)
            finally:viewer.close()

    def test_admin_and_physical_delete_still_forbidden(self):
        for path in ('/api/users','/api/users/inspector','/api/roles','/api/sites/s1/access'):
            self.assertNotEqual(self.inspector.post(path,json={'role':'manager'}).status_code,200)
        self.assertNotEqual(self.manager.delete('/api/sites/s1').status_code,200)
        self.assertNotEqual(self.inspector.delete('/api/sites/s1').status_code,200)
        self.assertEqual(self.inspector.get('/api/me').json()['role'],'inspector')


class PolicyProof(unittest.TestCase):
    def test_owner_policy_operations_require_fresh_complete_independent_restore_proof(self):
        import os,time,tempfile
        from pathlib import Path
        from server.site_passports import verified_proof
        from server.pg_backup import BackupError
        from server.pg_admin import TABLES
        with self.assertRaises(BackupError) as missing:verified_proof(None)
        self.assertEqual(missing.exception.code,'PG_SITE_POLICY_BACKUP_REQUIRED')
        with tempfile.TemporaryDirectory() as folder:
            p=Path(folder)/'restore.json'
            p.write_text(json.dumps({'verified':False,'tables':{}}))
            with self.assertRaises(BackupError):verified_proof(p)
            p.write_text(json.dumps({'verified':True,'sessions_revoked':True,'tables':{t:{'count':0,'sha256':'0'*64} for t in TABLES}}))
            self.assertEqual(len(verified_proof(p)['tables']),16)
            os.utime(p,(time.time()-3601,time.time()-3601))
            with self.assertRaises(BackupError) as stale:verified_proof(p)
            self.assertEqual(stale.exception.code,'PG_SITE_POLICY_BACKUP_STALE')
