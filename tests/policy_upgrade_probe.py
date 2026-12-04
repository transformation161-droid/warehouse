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
                '-v',str(Path('tests/amvera_tls_proxy.py').resolve())+':/test/proxy.py:ro','--entrypoint','python',image,'/test/proxy.py',stdout=subprocess.DEVNULL)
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
                with psycopg.connect(env['source']['root'],autocommit=True) as control:
                    control.execute("alter role ksu_admin set "+timeout_name+"='400ms'")
                with psycopg.connect(env['source']['admin'],autocommit=True) as holder:
                    holder.execute('select pg_advisory_lock(170009)')
                    assert ok('admin','probe','--role','admin')['connected']
                    failed=command('admin','upgrade-sites','--source','/output/restore.json',old='candidate')
                    assert failed.returncode!=0
                    safe=failed.stderr.strip().splitlines()[-1]
                    assert 'Managed PostgreSQL operation refused:' in safe
                    result['cases'][timeout_name]={'probe_connected':True,'operation_refused':True,'legacy_diagnostic':safe}
                with psycopg.connect(env['source']['root'],autocommit=True) as control:control.execute("alter role ksu_admin reset "+timeout_name)
                assert facts()==original
                with psycopg.connect(env['source']['admin']) as con:
                    assert con.execute("select to_regprocedure('ksu.site_passport_version()')").fetchone()[0] is None
            good=ok('admin','upgrade-sites','--source','/output/restore.json','--output','/output/upgraded.json',old='candidate')
            assert good['business_data_unchanged'] and facts()==original
            with psycopg.connect(env['source']['admin']) as con:result['contracts']['installed-inventory']=metadata(con)
            result['cases']['same_profile_and_image_upgrade_without_contention']={'passed':True}
            # Additional no-inventory contract is generated on an empty independent target.
            with psycopg.connect(env['source']['admin']) as con:
                con.execute("drop function ksu.inventory_count_version()")
                from server.pg_admin import ROOT
                con.execute((ROOT/'server/postgres/006_site_passports.sql').read_text())
                result['contracts']['installed-no-inventory']=metadata(con)
            (out/'probe.json').write_text(json.dumps(result,indent=2))
            print(json.dumps(result,indent=2))
            return result
        finally:docker('rm','-f',proxy,check=False,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--image',required=True);p.add_argument('--output',required=True);a=p.parse_args();run(a.image,a.output)
