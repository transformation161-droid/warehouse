"""Actual owner Prepare/Backup/Restore/Upgrade/Publish/Rollback against disposable PG17.5.
No cloud endpoint: only localhost HTTPS and a local bare Git remote. PowerShell process
adapter permits a disposable Docker network; actual scripts, SQL, dumps and Git run.
"""
import argparse
import hashlib
import http.cookiejar
import json
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import time
import urllib.request
from uuid import uuid4

import psycopg
from psycopg.conninfo import conninfo_to_dict,make_conninfo
from deploy.release_candidate.bundle import export,verify
from server.pg_admin import fingerprints
from tests.managed_pg_environment import environment
from tests.pg_environment import docker,unused_port
from tests.policy_upgrade_probe import PG175,HOST,PRODUCTION
from tests.test_production_init import approved
from tests.release_volume_fixture import populate
from tests.release_client_cleanup import check as check_client_cleanup

PINNED='postgres:17-bookworm@sha256:839fbb5a4942a7758dd93e18b42ea5649807491a0545b5eeeb8f0b8bb11857a5'


def run(image,out):
    out=Path(out);out.mkdir(parents=True,exist_ok=True)
    sha=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()
    docker('pull',PG175,stdout=subprocess.DEVNULL);docker('pull',PINNED,stdout=subprocess.DEVNULL)
    with environment(amvera=True,image=PG175) as env:
        root=env['root'];root.chmod(0o700)
        kit=root/'kit';kit.mkdir();old=root/'old';export(PRODUCTION,old,'postgresql');old.chmod(0o755)  # Public code mounted for container UID 10001.
        export(sha,kit/'app-source','postgresql');assert verify(kit/'app-source')==sha
        previous_candidate=root/'previous-candidate'
        export('d25e5e1b343609e046261e95258d449e59b213a2',previous_candidate,'postgresql')
        tools=kit/'owner-tools';tools.mkdir()
        for name in ('Invoke-OwnerRelease.ps1','Invoke-ManagedPostgres.ps1','Test-ManagedPostgresBackup.ps1'):
            shutil.copyfile(Path('tools')/name,tools/name)
        (kit/'release-info.json').write_text(json.dumps({'source_sha':sha,'production_base':PRODUCTION}))
        docker('tag',image,'ksu-owner-release:'+sha[:12])
        repo=root/'repository';shutil.copytree(old,repo)
        remote=root/'delivery.git'
        def git(folder,*args):
            return subprocess.check_output(['git','-c','core.autocrlf=false','-c','core.eol=lf','-C',str(folder),*args],stderr=subprocess.DEVNULL,text=True).strip()
        subprocess.run(['git','init','--bare',str(remote)],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        git(repo,'init','-b','master');git(repo,'config','user.name','Synthetic Owner')
        git(repo,'config','user.email','synthetic@example.invalid');git(repo,'add','--all')
        git(repo,'commit','-m','Synthetic production source');git(repo,'remote','add','origin',str(remote));git(repo,'push','-u','origin','master')
        before=git(repo,'rev-parse','HEAD')
        for role,field in [('admin','KSU_PG_ADMIN_DSN'),('backup','KSU_PG_BACKUP_DSN'),('runtime','KSU_DATABASE_URL'),('owner','KSU_PG_BOOTSTRAP_DSN')]:
            values=conninfo_to_dict(env['source']['container_'+role]);values.update(host=HOST,sslmode='require');values.pop('sslrootcert',None)
            file=root/(role+'.env');file.write_text(field+'='+make_conninfo(**values)+'\nKSU_PG_TRANSPORT_PROFILE=amvera-external\nKSU_AMVERA_PG_EXTERNAL_HOST='+HOST+'\n');file.chmod(0o600)
        config=root/'setup.json';config.write_text(json.dumps(approved()))
        output=root/'initial';output.mkdir()
        common=['--read-only','--cap-drop','ALL','--security-opt','no-new-privileges','--tmpfs','/tmp:rw,nosuid,nodev,size=128m',
                '--network',env['network'],'-v',str(old)+':/prior:ro','-v',str(env['pki'])+':/tls:ro']
        proxy='owner-ingress-'+uuid4().hex[:8];app_name='owner-app-'+uuid4().hex[:8]
        port=unused_port();origin='https://127.0.0.1:'+str(port)
        context=ssl.create_default_context(cafile=str(env['pki']/'cert.pem'))
        logs=[];work=root/'release'
        def server_signals():
            raw=docker('logs',env['network']+'-source',capture_output=True,text=True)
            data=raw.stdout+raw.stderr
            signals=('idle-in-transaction timeout','transaction timeout','statement timeout','No space left on device','out of memory','Connection reset by peer','Broken pipe')
            return {phrase:data.count(phrase) for phrase in signals}
        def cli(role,op,*args,input=None):
            call=docker('run','--rm','-i','--user',f'{os.getuid()}:{os.getgid()}',*common,
                '--env-file',str(root/(role+'.env')),'-v',str(config)+':/setup.json:ro','-v',str(output)+':/output',
                '-w','/prior','--entrypoint','python',image,'-m','server.managed_pg',op,*args,
                check=False,capture_output=True,text=True,input=input)
            assert call.returncode==0,'Synthetic source setup failed: '+op
            return json.loads(call.stdout)
        def health():
            return json.loads(urllib.request.urlopen(origin+'/api/health',context=context,timeout=10).read())
        def start_app(build):
            docker('rm','-f',app_name,check=False,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            (env['pki']/'key.pem').chmod(0o644)  # Synthetic HTTPS key only, never corporate material.
            code="import os,uvicorn;from server.app import create_app;uvicorn.run(create_app('postgresql',os.environ['TEST_ORIGIN'],True),host='0.0.0.0',port=8000,ssl_certfile='/tls/cert.pem',ssl_keyfile='/tls/key.pem',log_level='error')"
            docker('run','-d','--name',app_name,*common,'--env-file',str(root/'runtime.env'),
                '--tmpfs','/work:rw,nosuid,nodev,uid=10001,gid=10001,size=1g','-p',f'127.0.0.1:{port}:8000',
                '-e','TEST_ORIGIN='+origin,'-e','KSU_RELEASE_BUILD_SHA='+build,'-e','KSU_WORK_DIR=/work',
                '-e','KSU_DEPLOYMENT_PROFILE=production','-e','KSU_SCHEMA_MODE=verified','-e','KSU_OFFLINE_MODE=off','-e','KSU_OFFLINE_DEPLOYMENT_ID='+('e'*32),
                '-e','KSU_VIEWER_ACCESS=enabled','-e','KSU_INVENTORY_PLAN_ENABLED=on','-e','KSU_WRITEOFF_ANALYTICS_ENABLED=on',
                *(['-w','/prior'] if build==PRODUCTION else []),'--entrypoint','python',image,'-c',code,stdout=subprocess.DEVNULL)
            for _ in range(90):
                try:
                    value=health()
                    if value.get('status')=='ok' and value.get('build')==build:return
                except Exception:pass
                time.sleep(.2)
            raise AssertionError('Actual synthetic HTTPS application did not become ready')
        def action(name,expected=0,paused=False,confirm=False):
            args=['pwsh','-NoProfile','-File','tests/owner_release_e2e.ps1','-Kit',str(kit),'-TestRoot',str(root),'-TestAction',name,
                  '-TestWorkDirectory',str(work),'-TestRepository',str(repo),'-TestRemote',str(remote),'-TestOrigin',origin,'-TestSha',sha,'-TestNetwork',env['network'],
                  '-TestCa',str(env['pki']/'cert.pem'),*(['-Paused'] if paused else []),*(['-Confirm'] if confirm else [])]
            events_before=server_signals()
            call=subprocess.run(args,capture_output=True,text=True,timeout=360)
            combined=call.stdout+call.stderr;logs.append(combined)
            secrets=[*env['passwords'].values(),conninfo_to_dict(env['source']['root'])['password']]
            for c in (output/'production/credentials.json',):
                if c.exists():secrets.extend(v['password'] for v in json.loads(c.read_text())['accounts'].values())
            for private_env in root.rglob('local-*.env'):
                for line in private_env.read_text().splitlines():
                    key,_,value=line.partition('=')
                    if key=='POSTGRES_PASSWORD':secrets.append(value)
                    if key.endswith('_DSN'):
                        secrets.append(value)
                        if conninfo_to_dict(value).get('password'):secrets.append(conninfo_to_dict(value)['password'])
            assert not any(v in combined for v in secrets),'Secret leaked in actual owner script output'
            if (call.returncode==0)!=(expected==0):
                # PS fixed error codes only; never dump private input or Docker inspect.
                lines=[line for line in combined.splitlines() if 'KSU_RELEASE_' in line or 'SAFE POLICY DIAGNOSTIC:' in line or 'SYNTHETIC_TOOL_REFUSED:' in line]
                latest=sorted(work.rglob('site-policy.json'),key=lambda f:f.stat().st_mtime,reverse=True)
                safe={'action':name,'server_signal_delta':{key:value-events_before[key] for key,value in server_signals().items()}}
                if latest:
                    report=json.loads(latest[0].read_text())
                    safe.update({key:report.get(key) for key in ('code','stage','diagnostic','timeouts','rollback_confirmed','transaction_committed')})
                    safe['last_completed']=report.get('completed',[])[-6:]
                (out/'owner-failure-safe.json').write_text(json.dumps(safe,indent=2))
                raise AssertionError(name+' unexpected exit '+str(call.returncode)+'; '+str(lines[-5:])+'; safe server context: '+json.dumps(safe))
            return combined
        def state():return json.loads((work/'release-state.json').read_text())
        def facts():
            with psycopg.connect(env['source']['admin'],application_name='ksu-volume-baseline') as con:
                con.execute('set transaction isolation level repeatable read read only');return fingerprints(con,True)
        def table_reads():
            with psycopg.connect(env['source']['admin'],autocommit=True) as con:
                for _ in range(50):
                    if not con.execute("select exists(select 1 from pg_stat_activity where application_name in ('ksu-volume-baseline','ksu-site-policy-v2'))").fetchone()[0]:break
                    time.sleep(.02)
                con.execute('select pg_stat_clear_snapshot()')
                return dict(con.execute("select relname,seq_tup_read+idx_tup_fetch from pg_stat_all_tables where schemaname='ksu' and relname in ('audit','records','media')").fetchall())
        def operations():return (root/'operations.txt').read_text().splitlines()
        def api_write_and_read(write=True):
            credentials=json.loads((output/'production/credentials.json').read_text())['accounts']['manager']
            jar=http.cookiejar.CookieJar();opener=urllib.request.build_opener(urllib.request.HTTPSHandler(context=context),urllib.request.HTTPCookieProcessor(jar))
            def request(path,payload=None,csrf=None):
                headers={'Origin':origin}
                if csrf:headers['X-CSRF-Token']=csrf
                raw=json.dumps(payload).encode() if payload is not None else None
                if raw:headers['Content-Type']='application/json'
                return json.loads(opener.open(urllib.request.Request(origin+path,data=raw,headers=headers),timeout=60).read())
            login=request('/api/login',{'username':credentials['username'],'password':credentials['password']})
            if write:
                request('/api/changes',{'mutationId':uuid4().hex,'changes':[{'collection':'findings','id':'after-publish','expectedVersion':0,
                    'data':{'siteId':'qa-site','title':'SYNTHETIC after publication'}}]},login['csrf'])
            values=request('/api/state')
            assert any(row['id']=='after-publish' for row in values['findings'])
        try:
            docker('run','-d','--name',proxy,*common,'--user',f'{os.getuid()}:{os.getgid()}','--network-alias',HOST,
                '-v',str(Path('tests/amvera_tls_proxy.py').resolve())+':/proxy.py:ro','--entrypoint','python',image,'/proxy.py',stdout=subprocess.DEVNULL)
            for _ in range(50):
                try:cli('owner','probe','--role','bootstrap');break
                except AssertionError:time.sleep(.1)
            else:raise AssertionError('Synthetic ingress failed')
            cli('owner','bootstrap',input=json.dumps(env['passwords']))
            cli('admin','init-schema')
            with psycopg.connect(env['source']['admin']) as con:
                assert con.info.server_version==170005
                con.execute((old/'server/postgres/005_inventory_count.sql').read_text())
            cli('admin','init-production','--source','/setup.json','--output','/output/production')
            credentials=json.loads((output/'production/credentials.json').read_text())['accounts']
            volume=populate(env['source']['admin'],credentials['manager']['id'])
            print('Synthetic release volume: '+json.dumps(volume),flush=True)
            start_app(PRODUCTION);baseline=facts()
            # One diagnostic comparison in CI, never part of the owner procedure:
            # exact d25 reader, same large rows, protected client and ingress route.
            started=time.monotonic()
            previous=docker('run','--rm','--pull','never',*common,'--user',f'{os.getuid()}:{os.getgid()}',
                '--cpus','.5','--memory','1g','--memory-swap','1g','--env-file',str(root/'admin.env'),
                '-v',str(previous_candidate)+':/previous-candidate:ro','-v',str(output)+':/output',
                '-w','/previous-candidate','--entrypoint','python',image,'-m','server.managed_pg','check-sites',
                '--role','admin','--output','/output/d25-readiness.json',capture_output=True,text=True,check=False)
            previous_report=json.loads((output/'d25-readiness.json').read_text())
            volume['previous_d25_full_readiness_seconds']=round(time.monotonic()-started,3)
            if previous.returncode==0:
                assert previous_report['tables']==baseline and len(baseline)==16
                comparison={'outcome':'passed','same_16_fingerprints':True}
            else:
                # The accepted old candidate is under investigation, not a gate
                # that may suppress testing the fixed owner procedure.
                assert previous_report['status']=='refused' and 'diagnostic' in previous_report
                server_output=docker('logs',env['network']+'-source',capture_output=True,text=True)
                server_log=server_output.stdout+server_output.stderr
                signals=('idle-in-transaction timeout','transaction timeout','statement timeout','No space left on device','out of memory','Connection reset by peer')
                comparison={'outcome':'refused','diagnostic':previous_report['diagnostic'],
                    'last_completed':previous_report['completed'][-6:],
                    'timeouts':previous_report.get('timeouts'),
                    'server_signals':{phrase:server_log.count(phrase) for phrase in signals}}
            volume['previous_d25_readiness']=comparison
            print('Previous d25 reader comparison: '+json.dumps(comparison),flush=True)
            # Admin reads using the successful backup's reader/transaction defaults,
            # on the very same ingress and protected resource limits.
            reference_name='synthetic-backup-reader-'+uuid4().hex[:8]
            reference_code="""import json,os
from pathlib import Path
from server.pg_transport import connect
from server.pg_admin import fingerprints
with connect(os.environ['KSU_PG_ADMIN_DSN'],connect_timeout=10,application_name='ksu-volume-baseline') as con:
 con.execute('set transaction isolation level repeatable read read only')
 values=fingerprints(con,True)
Path('/output/reference.json').write_text(json.dumps(values))
"""
            try:
                reference=docker('run','--rm','--pull','never','--name',reference_name,*common,
                    '--user',f'{os.getuid()}:{os.getgid()}','--cpus','.5','--memory','1g','--memory-swap','1g',
                    '--env-file',str(root/'admin.env'),'-v',str(output)+':/output',
                    '--entrypoint','python',image,'-c',reference_code,capture_output=True,text=True,check=False,timeout=180)
                assert reference.returncode==0,'Backup-style admin reader failed on controlled ingress'
                assert json.loads((output/'reference.json').read_text())==baseline
                volume['backup_style_admin_reader_same_16_fingerprints']=True
            finally:docker('rm','-f',reference_name,check=False,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            # Actual Prepare -> real backup -> independent protected local PG restore.
            reads_before=table_reads()
            action('Prepare');assert state()['stage']=='prepared'
            reads_after=table_reads()
            prepare_reads={t:reads_after[t]-reads_before[t] for t in reads_before}
            assert all(0<=n<100 for n in prepare_reads.values()), 'Prepare read full business contents: '+str(prepare_reads)
            volume['prepare_tuple_reads']=prepare_reads
            ready=json.loads(Path(state()['readinessPath']).read_text())
            assert ready['fingerprints_computed'] is False and ready['tables_accessible']==16 and ready['rollback_confirmed']
            assert 'tables' not in ready
            assert not any(step['stage'].startswith('readiness.fingerprints') for step in ready['completed'])
            action('Backup',paused=True)
            saved=state();proof=json.loads(Path(saved['proofPath']).read_text())
            assert proof['verified'] and proof['sessions_revoked'] and proof['tables']==baseline and len(baseline)==16
            assert operations().count('backup')==operations().count('restore')==1
            backup_hash=saved['backupHash'];proof_hash=saved['proofHash']
            cleanup=check_client_cleanup(image,env,root/'admin.env',Path(saved['proofPath']),root/'client-faults')
            assert facts()==baseline
            print('Actual interrupted-client cleanup: '+json.dumps(cleanup),flush=True)
            # Metadata for the owner's prior unpublished e733 checkpoint; the backup
            # and independent restore above are real, not a forged proof.
            prior=root/'prior-unpublished-checkpoint';prior.mkdir(mode=0o700)
            previous=dict(saved,sha='e733af976cabddea52a2b4f548fbc92a49f93aae')
            (prior/'release-state.json').write_text(json.dumps(previous))
            preferences=root/'local-app-data/INSTRAKT/owner-release-preferences.json'
            preferences.write_text(json.dumps({'workDirectory':str(prior),'backupEnv':str(root/'backup.env')}))
            old_state_hash=hashlib.sha256((work/'release-state.json').read_bytes()).hexdigest();old_work=work
            work=root/'release-next-candidate'
            action('Prepare')
            assert state()['backupReusedFrom']==previous['sha']
            assert state()['backupHash']==backup_hash and state()['proofHash']==proof_hash
            assert hashlib.sha256((old_work/'release-state.json').read_bytes()).hexdigest()==old_state_hash
            assert operations().count('backup')==operations().count('restore')==1
            # No blind retry or bypassing the policy gate after a genuine refused transaction.
            with psycopg.connect(env['source']['admin']) as holder:
                holder.execute('select pg_advisory_xact_lock(170009)')
                failed=action('Upgrade',expected=1,paused=True)
                assert 'PG_SITE_LOCK_BUSY' in failed and 'locks.advisory' in failed
                assert facts()==baseline
            assert 'SITE_POLICIES_NOT_INSTALLED' in action('Publish',expected=1,paused=True,confirm=True)
            assert git(remote,'rev-parse','master')==before
            before_upgrade_verifies=operations().count('verify')
            action('Upgrade',paused=True);action('Upgrade',paused=True)
            assert operations().count('verify')==before_upgrade_verifies, 'Duplicate pre-upgrade full scan'
            ready=json.loads(Path(state()['policyReport']).read_text())
            assert ready['business_tables_verified']==16 and ready['business_data_unchanged']
            saved=state();assert saved['backupHash']==backup_hash and saved['proofHash']==proof_hash
            assert operations().count('backup')==operations().count('restore')==1
            assert operations().count('upgrade-sites')==2  # one refused, one committed, third skips DDL.
            action('Rollback',paused=True,confirm=True)
            assert git(remote,'rev-parse','master')==before and facts()==baseline
            action('Upgrade',paused=True)
            assert operations().count('backup')==operations().count('restore')==1
            action('Publish',paused=True,confirm=True)
            assert git(remote,'rev-parse','master')==state()['commit']
            start_app(sha);assert health()['build']==sha
            api_write_and_read();after_new_write=facts();assert after_new_write!=baseline
            # Rollback refreshes proof only because real new data exists; it never restores the source.
            action('Rollback',paused=True,confirm=True)
            assert operations().count('backup')==operations().count('restore')==2
            assert facts()==after_new_write
            assert git(remote,'rev-parse','master')==state()['rollback']
            assert git(remote,'rev-parse','master^{tree}')==git(repo,'rev-parse',before+'^{tree}')
            start_app(PRODUCTION);api_write_and_read(False)
            assert facts()==after_new_write
            result={'synthetic_only':True,'production_contacted':False,'server_version':170005,'source_sha':sha,'volume':volume,
                'prepare_has_no_fingerprints':True,'client_cleanup':cleanup,'no_redundant_pre_upgrade_full_scan':True,
                'actual_owner_main':True,'actual_owner_scripts':True,'prepare_readonly_admin_and_backup_readiness':True,
                'actual_backup_and_independent_restore_all_16':True,'blocked_advisory_and_safe_resume':True,
                'publish_refused_before_policies':True,'unpublished_policy_only_rollback':True,'verified_snapshot_and_proof_reused':True,'prior_candidate_backup_import':True,'prior_checkpoint_metadata_fixture':True,'idempotent_upgrade':True,
                'actual_git_publish_and_revert_local_bare_only':True,'real_https_old_new_old_application':True,
                'new_data_survives_code_and_policy_rollback':True,'secrets_in_logs':False,
                'native_windows_docker_e2e_tested':False,
                'adapters':['local bare remote whitelist','verified localhost HTTPS health via Python',
                            'actual PS child scripts in-process to attach disposable network','synthetic bind files under 0700 parent']}
            (out/'owner-e2e.json').write_text(json.dumps(result,indent=2))
            print(json.dumps(result));return result
        finally:
            for name in (app_name,proxy):docker('rm','-f',name,check=False,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--image',required=True);p.add_argument('--output',required=True)
    a=p.parse_args();run(a.image,a.output)
