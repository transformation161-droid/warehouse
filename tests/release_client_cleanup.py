"""Real killed/frozen policy clients; bounded PostgreSQL cleanup, disposable PG only."""
import json
import os
from pathlib import Path
import subprocess
import time
from uuid import uuid4

import psycopg
from psycopg.conninfo import make_conninfo
from tests.pg_environment import docker


def check(image,env,admin_env,proof,output):
    output=Path(output);output.mkdir()
    root_dsn=make_conninfo(env['source']['root'],dbname=env['source']['database'])
    reports={}
    def clients():
        with psycopg.connect(root_dsn,autocommit=True) as con:
            return [r[0] for r in con.execute("select pid from pg_stat_activity where datname=current_database() and application_name='ksu-site-policy-v2'").fetchall()]
    with psycopg.connect(root_dsn) as con:
        con.execute("alter role ksu_admin set idle_in_transaction_session_timeout='5s'")
        con.execute("alter role ksu_admin set transaction_timeout='30s'")
    try:
        for mode in ('kill','pause'):
            name='synthetic-policy-'+mode+'-'+uuid4().hex[:8];report=output/(mode+'.json')
            try:
                assert not clients()
                docker('run','-d','--pull','never','--name',name,'--network',env['network'],
                    '--user',f'{os.getuid()}:{os.getgid()}','--read-only','--cap-drop','ALL','--security-opt','no-new-privileges',
                    '--cpus','.5','--memory','1g','--memory-swap','1g','--tmpfs','/tmp:rw,nosuid,nodev,size=32m',
                    '--env-file',str(admin_env),'-v',str(proof)+':/proof.json:ro','-v',str(output)+':/output',
                    '--entrypoint','python',image,'-m','server.managed_pg','upgrade-sites','--source','/proof.json',
                    '--output','/output/'+mode+'.json',stdout=subprocess.DEVNULL)
                stage=None
                for _ in range(1500):
                    if report.exists():
                        value=json.loads(report.read_text())
                        stage=value['stage']
                        if stage=='fingerprints.before.audit':
                            with psycopg.connect(root_dsn,autocommit=True) as observer:
                                cursor_open=observer.execute("select exists(select 1 from pg_stat_activity where application_name='ksu-site-policy-v2' and query like %s)",('%verify_audit%',)).fetchone()[0]
                            if cursor_open:break
                        assert value['status']!='refused','Synthetic fault client refused before pause: '+str(value.get('diagnostic'))
                    time.sleep(.02)
                assert stage=='fingerprints.before.audit','Did not reach actual audit cursor'
                pids=clients();assert len(pids)==1
                before_log=docker('logs',env['network']+'-source',capture_output=True,text=True)
                previous_timeout_events=(before_log.stdout+before_log.stderr).count('idle-in-transaction timeout')
                previous_timeout_events+=(before_log.stdout+before_log.stderr).count('due to transaction timeout')
                started=time.monotonic()
                docker(mode,name,stdout=subprocess.DEVNULL)
                # Frozen client cannot run Python finally or send ROLLBACK.
                # Session guards must release locks without operator termination.
                for _ in range(350):
                    if not clients():break
                    time.sleep(.1)
                else:raise AssertionError('Orphan administrative transaction survived the configured 30s hard bound')
                elapsed=time.monotonic()-started
                with psycopg.connect(root_dsn) as con:
                    assert not con.execute('select exists(select 1 from pg_locks where pid=any(%s))',(pids,)).fetchone()[0]
                    assert con.execute("select to_regprocedure('ksu.site_passport_version()')").fetchone()[0] is None
                if mode=='pause':
                    after_log=docker('logs',env['network']+'-source',capture_output=True,text=True)
                    timeout_events=(after_log.stdout+after_log.stderr).count('idle-in-transaction timeout')
                    timeout_events+=(after_log.stdout+after_log.stderr).count('due to transaction timeout')
                    assert timeout_events>previous_timeout_events, 'Server guard, not proxy EOF, must terminate a frozen transaction'
                    docker('unpause',name,stdout=subprocess.DEVNULL)
                    ended=subprocess.run(['docker','wait',name],capture_output=True,text=True,timeout=20)
                    assert ended.returncode==0 and ended.stdout.strip()!='0'
                    refused=json.loads(report.read_text())
                    assert refused['status']=='refused' and refused['requires_state_check']
                    assert not any(step['stage'].startswith('ddl.') for step in refused['completed'])
                reports[mode]={'passed':True,'interrupted_stage':stage,'named_audit_cursor_observed':True,'backend_gone':True,'all_backend_locks_released':True,
                               'seconds_until_cleanup':round(elapsed,3),'manual_termination_used':False}
            finally:
                docker('unpause',name,check=False,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                docker('rm','-f',name,check=False,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    finally:
        with psycopg.connect(root_dsn) as con:
            con.execute('alter role ksu_admin reset idle_in_transaction_session_timeout')
            con.execute('alter role ksu_admin reset transaction_timeout')
    return reports
