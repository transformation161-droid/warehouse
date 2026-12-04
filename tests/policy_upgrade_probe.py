"""PG17.5 + TLS-terminating synthetic Amvera ingress; exact released admin operation."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
from uuid import uuid4

import psycopg
from psycopg.conninfo import conninfo_to_dict,make_conninfo
from deploy.release_candidate.bundle import export
from server.pg_admin import fingerprints
from tests.managed_pg_environment import environment
from tests.pg_environment import docker
from tests.test_production_init import approved

PG175='postgres:17.5-bookworm'
HOST='synthetic-amvera.invalid'
PRODUCTION='1f484d0a89d93d71f02134008dada42f7197207f'


def metadata(con):
    con.execute('set local search_path=ksu,pg_catalog')
    functions={}
    for name in ('accessible','record_guard','site_passport_version','viewer_records','viewer_media_links','viewer_media','viewer_read_version'):
        row=con.execute("select prosrc from pg_proc where pronamespace='ksu'::regnamespace and proname=%s",(name,)).fetchone()
        functions[name]=hashlib.sha256(row[0].strip().encode()).hexdigest() if row else None
    policies={}
    for name,qual,check,permissive,command in con.execute("""select polname,pg_get_expr(polqual,polrelid),pg_get_expr(polwithcheck,polrelid),polpermissive,polcmd
      from pg_policy where polrelid='ksu.records'::regclass and polname='records_update'
      or polrelid='ksu.audit'::regclass and polname='audit_read' order by polname"""):
        value=[qual,check,permissive,command]
        policies[name]=hashlib.sha256(json.dumps(value,separators=(',',':')).encode()).hexdigest()
    return {'functions':functions,'policies':policies}


def run(image,out):
    out=Path(out);out.mkdir(parents=True,exist_ok=True)
    docker('pull',PG175,stdout=subprocess.DEVNULL)
    result={'production_contacted':False,'synthetic_only':True,'server_version':None,'cases':{},'contracts':{}}
    with environment(amvera=True,image=PG175) as env:
        root=env['root'];legacy=root/'legacy';export(PRODUCTION,legacy,'postgresql')
        prior=root/'prior';export('e733af976cabddea52a2b4f548fbc92a49f93aae',prior,'postgresql')
        config=root/'private-config.json';config.write_text(json.dumps(approved()))
        output=root/'output';output.mkdir()
        proxy='ksu-policy-ingress-'+uuid4().hex[:8]
        fault_control=root/'control';fault_control.mkdir()
        common=['--user',f'{os.getuid()}:{os.getgid()}','--read-only','--cap-drop','ALL','--security-opt','no-new-privileges',
                '--tmpfs','/tmp:rw,nosuid,nodev,size=128m','-v',str(env['pki'])+':/tls:ro','-v',str(output)+':/output',
                '-v',str(legacy)+':/legacy:ro','-v',str(prior)+':/prior:ro','-v',str(config)+':/input/config.json:ro']
        def command(role,operation,*args,old=False,input=None):
            field={'owner':'KSU_PG_BOOTSTRAP_DSN','admin':'KSU_PG_ADMIN_DSN','backup':'KSU_PG_BACKUP_DSN'}[role]
            values=conninfo_to_dict(env['source']['container_'+role]);values.update(host=HOST,sslmode='require');values.pop('sslrootcert',None)
            file=root/(uuid4().hex+'.env');file.write_text(field+'='+make_conninfo(**values)+'\nKSU_PG_TRANSPORT_PROFILE=amvera-external\nKSU_AMVERA_PG_EXTERNAL_HOST='+HOST+'\n');file.chmod(0o600)
            call=docker('run','--rm','-i','--pull','never','--network',env['network'],*common,'--env-file',str(file),
                *(['-w','/prior' if old=='candidate' else '/legacy'] if old else []),'--entrypoint','python',image,'-m','server.managed_pg',operation,*args,
                check=False,capture_output=True,text=True,input=input)
            return call
        def ok(role,operation,*args,**kwargs):
            call=command(role,operation,*args,**kwargs)
            assert call.returncode==0,operation+' failed: '+call.stderr[-1000:]
            return json.loads(call.stdout)
        def facts():
            with psycopg.connect(env['source']['admin']) as con:
                con.execute('set transaction isolation level repeatable read read only')
                return fingerprints(con,True)
        try:
            docker('run','-d','--pull','never','--name',proxy,'--network',env['network'],'--network-alias',HOST,*common,
                '-v',str(Path('tests/policy_tls_proxy.py').resolve())+':/test/proxy.py:ro','-v',str(fault_control)+':/test-control','--entrypoint','python',image,'/test/proxy.py',stdout=subprocess.DEVNULL)
            # Retry a read-only readiness probe only while the synthetic ingress starts.
            for _ in range(50):
                call=command('owner','probe','--role','bootstrap')
                if call.returncode==0:break
                time.sleep(.1)
            else:raise AssertionError('Synthetic ingress failed to start')
            ok('owner','bootstrap',input=json.dumps(env['passwords']))
            ok('admin','init-schema',old=True)
            with psycopg.connect(env['source']['admin']) as con:
                assert con.info.server_version==170005;result['server_version']=con.info.server_version
                result['contracts']['legacy-no-inventory']=metadata(con)
            # Exact production plan-count policies, before passports.
            sql=(legacy/'server/postgres/005_inventory_count.sql').read_text()
            with psycopg.connect(env['source']['admin']) as con:con.execute(sql)
            ok('admin','init-production','--source','/input/config.json','--output','/output/production',old=True)
            with psycopg.connect(env['source']['admin']) as con:result['contracts']['legacy-inventory']=metadata(con)
            original=facts()
            # A real, independently restored package/proof; never forge a restore proof.
            ok('backup','backup','--output','/output/probe.ksubackup')
            from server.pg_backup import restore_database
            from tests.pg_tools import prepare
            from unittest.mock import patch
            with patch.dict(os.environ,prepare(PG175,root/'pg-tools')):
                restored=restore_database(output/'probe.ksubackup',env['restored']['admin'],'ksu_runtime','ksu_backup')
            proof=output/'restore.json';proof.write_text(json.dumps(restored))
            assert restored['tables']==original and len(original)==16
            # This SELECT succeeds while another session owns the application advisory lock.
            for timeout_name in ('statement_timeout','transaction_timeout'):
                with psycopg.connect(make_conninfo(env['source']['root'],dbname=env['source']['database']),autocommit=True) as control:
                    control.execute("alter role ksu_admin set "+timeout_name+"='400ms'")
                with psycopg.connect(env['source']['admin'],autocommit=True) as holder:
                    holder.execute('select pg_advisory_lock(170009)')
                    assert ok('admin','probe','--role','admin')['connected']
                    failed=command('admin','upgrade-sites','--source','/output/restore.json',old='candidate')
                    assert failed.returncode!=0
                    safe=failed.stderr.strip().splitlines()[-1]
                    assert 'Managed PostgreSQL operation refused:' in safe
                    result['cases'][timeout_name]={'probe_connected':True,'operation_refused':True,'legacy_diagnostic':safe}
                    refusal=command('admin','check-sites','--role','admin','--output','/output/budget.json')
                    assert refusal.returncode!=0
                    budget=json.loads((output/'budget.json').read_text())
                    assert budget['code']=='PG_SITE_TIMEOUT_BUDGET' and budget['diagnostic']['stage']=='session'
                    assert budget['diagnostic']['reason']=='INHERITED_MAINTENANCE_BUDGET_TOO_SMALL'
                    result['cases']['new_preflight_'+timeout_name+'_budget']={'passed':True}
                with psycopg.connect(make_conninfo(env['source']['root'],dbname=env['source']['database']),autocommit=True) as control:control.execute("alter role ksu_admin reset "+timeout_name)
                assert facts()==original
                with psycopg.connect(env['source']['admin']) as con:
                    assert con.execute("select to_regprocedure('ksu.site_passport_version()')").fetchone()[0] is None
            good=ok('admin','upgrade-sites','--source','/output/restore.json','--output','/output/upgraded.json',old='candidate')
            assert good['business_data_unchanged'] and facts()==original
            with psycopg.connect(env['source']['admin']) as con:result['contracts']['installed-inventory']=metadata(con)
            result['cases']['same_profile_and_image_upgrade_without_contention']={'passed':True}
            # The new operations inspect real committed catalog state and actual
            # privileges before every retry. A lost COMMIT reply is a genuine wire fault.
            with psycopg.connect(make_conninfo(env['source']['root'],dbname=env['source']['database'])) as raw:
                raw.execute("alter role ksu_backup set default_transaction_read_only=on")
            backup_ready=ok('backup','check-sites','--role','backup','--output','/output/backup-ready.json')
            assert backup_ready['readiness_verified']
            result['cases']['backup_role_default_readonly_supported']={'passed':True}
            current=ok('admin','check-sites','--role','admin','--output','/output/check.json')
            assert current['readiness_verified'] and current['policy_state']=='installed'
            assert current['fingerprints_computed'] is False and current['tables_accessible']==16
            ready_report=json.loads((output/'check.json').read_text())
            assert 'tables' not in ready_report and ready_report['rollback_confirmed']
            assert not any(step['stage'].startswith('readiness.fingerprints') for step in ready_report['completed'])
            new=ok('admin','upgrade-sites','--source','/output/restore.json','--output','/output/noop.json')
            assert new['status']=='already_applied' and new['business_tables_verified']==0 and new['policy_changed'] is False
            ok('admin','rollback-sites','--source','/output/restore.json','--output','/output/down.json')
            for lock_kind in ('advisory','table'):
                with psycopg.connect(env['source']['admin']) as holder:
                    holder.execute('select pg_advisory_xact_lock(170009)' if lock_kind=='advisory' else 'select * from ksu.records')
                    failed=command('admin','upgrade-sites','--source','/output/restore.json','--output','/output/failed-'+lock_kind+'.json')
                    assert failed.returncode!=0
                    diagnostic=json.loads((output/('failed-'+lock_kind+'.json')).read_text())
                    assert diagnostic['diagnostic']['stage']=='locks.'+('advisory' if lock_kind=='advisory' else 'tables')
                    assert diagnostic['diagnostic']['reason'] in ('APPLICATION_WRITE_LOCK_BUSY','LOCK_NOT_AVAILABLE')
                    if lock_kind=='table':assert diagnostic['diagnostic']['sqlstate']=='55P03'
                    assert 'password' not in failed.stderr.lower() and 'PRIVATE' not in failed.stderr
                assert facts()==original
                assert ok('admin','site-policy-state','--role','admin')['policy_state']=='legacy'
                result['cases']['new_'+lock_kind+'_refusal_has_stage_and_unchanged_legacy_state']={'passed':True}
            # Real server-side DDL failures are injected only in the disposable cluster.
            for tag,stage in [('CREATE FUNCTION','ddl.policy'),('GRANT','grants.runtime')]:
                with psycopg.connect(make_conninfo(env['source']['root'],dbname=env['source']['database'])) as raw:
                    raw.execute("""create function public.ksu_test_reject_ddl() returns event_trigger language plpgsql as $ksu$
                    begin raise exception 'PRIVATE_SENTINEL_NOT_FOR_LOGS' using errcode='42501';end $ksu$""")
                    raw.execute("create event trigger ksu_test_reject_ddl on ddl_command_start when tag in ('"+tag+"') execute function public.ksu_test_reject_ddl()")
                failed=command('admin','upgrade-sites','--source','/output/restore.json','--output','/output/ddl-failure.json')
                assert failed.returncode!=0, 'Injected '+tag+' was not refused'
                assert 'PRIVATE_SENTINEL' not in failed.stderr, 'Unsafe exception text disclosed at '+stage
                diagnostic=json.loads((output/'ddl-failure.json').read_text())
                assert diagnostic['diagnostic']['stage']==stage,diagnostic['diagnostic']
                assert diagnostic['diagnostic']['sqlstate']=='42501'
                assert diagnostic['rollback_confirmed'] and facts()==original
                with psycopg.connect(make_conninfo(env['source']['root'],dbname=env['source']['database'])) as raw:
                    raw.execute('drop event trigger ksu_test_reject_ddl');raw.execute('drop function public.ksu_test_reject_ddl()')
                result['cases']['new_'+stage+'_atomic_rollback_and_safe_sqlstate']={'passed':True}
            (fault_control/'drop-commit').touch()
            failed=command('admin','upgrade-sites','--source','/output/restore.json','--output','/output/lost-commit.json')
            assert failed.returncode!=0 and not (fault_control/'drop-commit').exists()
            lost=json.loads((output/'lost-commit.json').read_text())
            assert lost['diagnostic']['stage']=='transaction.commit' and lost['transaction_committed'] is None
            assert facts()==original
            assert ok('admin','site-policy-state','--role','admin')['policy_state']=='installed'
            again=ok('admin','upgrade-sites','--source','/output/restore.json','--output','/output/retry.json')
            assert again['already_applied'] and facts()==original
            assert not any(step['stage']=='ddl.policy' or step['stage'].startswith('fingerprints.') for step in json.loads((output/'retry.json').read_text())['completed'])
            result['cases']['real_lost_commit_reply_detected_and_retry_does_not_repeat_ddl']={'passed':True}
            with psycopg.connect(make_conninfo(env['source']['root'],dbname=env['source']['database'])) as raw:
                raw.execute('alter role ksu_admin connection limit 0')
            refusal=command('admin','check-sites','--role','admin','--output','/output/limit.json')
            limit=json.loads((output/'limit.json').read_text())
            assert refusal.returncode!=0 and limit['diagnostic']['stage']=='connect.admin'
            assert limit['diagnostic']['reason']=='CONNECTION_LIMIT'
            with psycopg.connect(make_conninfo(env['source']['root'],dbname=env['source']['database'])) as raw:
                raw.execute('alter role ksu_admin connection limit -1')
            result['cases']['connection_limit_detected_before_maintenance']={'passed':True}
            # A marker that merely returns 1 must not hide an unrecognized partial catalog.
            with psycopg.connect(env['source']['admin']) as raw:
                raw.execute("create or replace function ksu.site_passport_version() returns integer language sql immutable as $$ select 1+0 $$")
            refusal=command('admin','check-sites','--role','admin','--output','/output/drift.json')
            drift=json.loads((output/'drift.json').read_text())
            assert refusal.returncode!=0 and drift['code']=='PG_SITE_POLICY_DRIFT' and facts()==original
            with psycopg.connect(env['source']['admin']) as raw:
                raw.execute("create or replace function ksu.site_passport_version() returns integer language sql immutable as $$ SELECT 1 $$")
            assert ok('admin','site-policy-state','--role','admin')['policy_state']=='installed'
            result['cases']['marker_alone_cannot_bypass_catalog_drift_gate']={'passed':True}
            # Additional no-inventory contract is generated on an empty independent target.
            with psycopg.connect(env['source']['admin']) as con:
                con.execute("drop function ksu.inventory_count_version()")
                from server.pg_admin import ROOT
                con.execute((ROOT/'server/postgres/006_site_passports.sql').read_text())
                result['contracts']['installed-no-inventory']=metadata(con)
            result['server_image']=docker('image','inspect',PG175,'--format','{{index .RepoDigests 0}}',capture_output=True,text=True).stdout.strip()
            (out/'probe.json').write_text(json.dumps(result,indent=2))
            print(json.dumps(result,indent=2))
            return result
        finally:docker('rm','-f',proxy,check=False,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--image',required=True);p.add_argument('--output',required=True);a=p.parse_args();run(a.image,a.output)
