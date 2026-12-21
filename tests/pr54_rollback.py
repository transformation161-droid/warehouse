"""Actual PG17 data/policy preservation and PowerShell code-only rollback against LOCAL Git."""
import argparse,json,os,shutil,subprocess,sys,time,re,zipfile
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4
import httpx,psycopg
from fastapi.testclient import TestClient
from deploy.release_candidate.bundle import export
from server.pg_admin import fingerprints
from server.pg_backup import backup_database,restore_database
from server.statement_policy import apply
from tests.writeoff_environment import pilot
from tests.pg_environment import unused_port,IMAGE
from tests.pg_tools import prepare
from tests.test_writeoff_statements import line

BASE='c2428c8b301c61112b9bb93f98204fd9c4ffaa65'
def command(*args,cwd=None,env=None):
    return subprocess.check_output(args,cwd=cwd,env=env,stderr=subprocess.STDOUT,text=True).strip()
def run(output):
    root=Path(output).resolve();root.mkdir()
    export(BASE,root/'old-source','postgresql')
    with pilot(independent_restore=True) as (app,accounts,pg):
        bindings=root/'bindings.json';bindings.write_text(json.dumps({'owner':'manager','editor':'inspector'}))
        # Restore accepted legacy guards in the DISPOSABLE database only.
        namespace={};exec((root/'old-source/server/decision_version_schema.py').read_text(),namespace)
        with psycopg.connect(pg['source']['admin']) as con:
            con.execute('set local search_path=ksu,pg_catalog')
            con.execute("alter policy imports_read on imports using(actor_role()='manager' or actor_id=ksu.actor_id())")
            for name,args in [('statement_bindings',''),('statement_can_edit',''),('statement_is_owner',''),('statement_access_version',''),('statement_version_security',''),('statement_record_security',''),('statement_replacement_security',''),('statement_retirement_security',''),('statement_was_deleted','text,text'),('statement_row_identity','text')]:
                con.execute('drop function if exists '+name+'('+args+') cascade')
            definitions=namespace['schema'](True)
            for table in ('decision_documents','decision_versions','decision_entries','decision_retirements'):
                guard=re.search(r'CREATE FUNCTION '+table+r'_guard\(\).*?\$\$;',definitions,re.S).group(0).replace('CREATE FUNCTION','CREATE OR REPLACE FUNCTION',1)
                con.execute(guard)
        env=dict(os.environ,KSU_PG_ADMIN_DSN=pg['source']['admin'])
        command(sys.executable,'-m','server.statement_policy','--bindings',str(bindings),'--output',str(root/'upgrade.json'),env=env)
        command(sys.executable,'-m','server.statement_policy','--bindings',str(bindings),'--output',str(root/'resume.json'),env=env)
        assert json.loads((root/'upgrade.json').read_text())['installed']
        command(sys.executable,'-m','server.statement_policy','--accounts','--output',str(root/'accounts.json'),env=env)
        assert {a['id'] for a in json.loads((root/'accounts.json').read_text())['accounts']}=={'manager','inspector'}
        with TestClient(app,headers={'Origin':'http://testserver'}) as client:
            response=client.post('/api/login',json={'username':'manager','password':accounts['manager']['password']})
            client.headers['X-CSRF-Token']=response.json()['csrf']
            response=client.post('/api/writeoff-statements',json={'operationId':uuid4().hex,'header':{'siteId':'s1','date':'2032-01-03','document':'DEMO-ROLLBACK','reportPeriod':'2032-Q1'},'rows':[line(toolType='DEMO new after upgrade',reimbursed='35.12')]})
            assert response.status_code==200,response.text
        def snapshot():
            with psycopg.connect(pg['source']['admin']) as con:
                data=fingerprints(con,True)
                policy=con.execute("select proname,pg_get_functiondef(oid) from pg_proc where pronamespace='ksu'::regnamespace order by proname,oid").fetchall()
                binding=con.execute('select ksu.statement_bindings()').fetchone()[0]
                return data,policy,binding
        before=snapshot()
        with patch.dict(os.environ,prepare(IMAGE,root/'pg-tools')):
            package=backup_database(pg['source']['backup'],root/'snapshot.ksubackup')
            proof=restore_database(root/'snapshot.ksubackup',pg['restored']['admin'],'ksu_runtime','ksu_backup')
            from server.managed_pg import verify_report
            from server.pg_operations import Trace
            from server.pg_backup import BackupError
            manifest_path=root/'current-manifest.json'
            with zipfile.ZipFile(root/'snapshot.ksubackup') as archive:
                manifest=json.loads(archive.read('manifest.json'))
            manifest_path.write_text(json.dumps(manifest))
            assert verify_report(pg['source']['backup'],manifest_path,Trace(root/'current.json'))['current_backup']
            manifest['tables']['audit']['count']+=1
            manifest_path.write_text(json.dumps(manifest))
            try:
                verify_report(pg['source']['backup'],manifest_path,Trace(root/'stale.json'))
                raise AssertionError('Changed snapshot accepted')
            except BackupError as error:
                assert error.code=='PG_BACKUP_NOT_CURRENT'
            assert json.loads((root/'stale.json').read_text())['code']=='PG_BACKUP_NOT_CURRENT'
            print('PASS: real PG17 backup role current/stale comparison and retained safe trace')
            assert proof['verified'] and len(proof['tables'])==16 and proof['tables']==package['tables']
        proofpath=root/'restore.json';proofpath.write_text(json.dumps(proof))
        work=root/'work';work.mkdir()
        sha=command('git','rev-parse','HEAD');export(sha,work/'source','postgresql')
        remote=root/'remote.git';command('git','init','--bare',str(remote))
        delivery=work/'delivery';shutil.copytree(root/'old-source',delivery)
        command('git','init','-b','master',cwd=delivery);command('git','config','user.name','Synthetic',cwd=delivery);command('git','config','user.email','synthetic@example.invalid',cwd=delivery)
        command('git','add','.',cwd=delivery);command('git','commit','-m','accepted PR52',cwd=delivery);base=command('git','rev-parse','HEAD',cwd=delivery)
        command('git','remote','add','origin',str(remote),cwd=delivery);command('git','push','-u','origin','master',cwd=delivery)
        for p in delivery.iterdir():
            if p.name!='.git':
                shutil.rmtree(p) if p.is_dir() else p.unlink()
        shutil.copytree(work/'source',delivery,dirs_exist_ok=True);command('git','add','-A',cwd=delivery);command('git','commit','-m','PR54',cwd=delivery)
        candidate=command('git','rev-parse','HEAD',cwd=delivery)
        bindings=root/'bindings.json';bindings.write_text(json.dumps({'owner':'manager','editor':'inspector'}))
        envfile=root/'backup.env';envfile.write_text('SYNTHETIC=true\n')
        ps=root/'rollback.ps1'
        ps.write_text(r'''
param($Driver,$Root,$Before,$Candidate,$BaseSha,$Backup,$Bindings,$Proof,$EnvFile)
. $Driver -LibraryOnly
function Invoke-ReleasePolicyCheck($Root,$s) {
    return [pscustomobject]@{policy_state='installed'}
}
# Only container transport is replaced by a host subprocess to the SAME CLI / real local PG.
function Invoke-ReleaseFinancialPolicy($Root,$s,[switch]$Upgrade,[switch]$CheckInstalled) {
    & python -m server.statement_policy --check --bindings $Bindings
    if ($LASTEXITCODE -ne 0) {throw 'real financial readiness failed'}
}
function Ensure-ReleaseCurrentBackup($Root,$s) { Assert-ReleaseBackup $s }
$s=[pscustomobject]@{oldBuild=$BaseSha;sha='';before=$Before;commit=$Candidate;published='';rollback='';stage='';requiredSitePolicy=1;adminEnv='';adminEnvHash='';readinessPath='';policyReport='';backupReusedFrom='';
 rollbackBackup=$Backup;rollbackBackupStartedAt=[DateTimeOffset]::UtcNow.ToString('o');backupPath=$Backup;backupHash=(Get-FileHash $Backup).Hash.ToLowerInvariant();proofPath=$Proof;proofHash=(Get-FileHash $Proof).Hash.ToLowerInvariant();verifiedAt=[DateTimeOffset]::UtcNow.ToString('o');backupStartedAt=[DateTimeOffset]::UtcNow.ToString('o');backupEnv=$EnvFile;backupEnvHash=(Get-FileHash $EnvFile).Hash.ToLowerInvariant()}
function Set-ReleaseSitePolicy {throw 'POLICY ROLLBACK MUST NEVER EXECUTE'}
Rollback-Release $Root $s
if ((Invoke-ReleaseGit (Join-Path $Root 'delivery') @('rev-parse','origin/master')).Text.Trim() -cne $Before) {throw 'unpublished cancellation pushed code'}
Invoke-ReleaseGit (Join-Path $Root 'delivery') @('push','origin',($Candidate+':refs/heads/master'))|Out-Null
$s.published=$Candidate
Rollback-Release $Root $s
Rollback-Release $Root $s
Invoke-ReleaseGit (Join-Path $Root 'delivery') @('diff','--exit-code',$Before,'HEAD','--','.')|Out-Null
''')
        env=dict(os.environ,KSU_PG_ADMIN_DSN=pg['source']['admin'])
        result=command('pwsh','-NoProfile','-File',str(ps),str(Path('tools/Invoke-OwnerRelease.ps1').resolve()),str(work),base,candidate,BASE,str(root/'snapshot.ksubackup'),str(bindings),str(proofpath),str(envfile),env=env)
        assert snapshot()==before,'Rollback changed source business rows, function definitions or bindings'
        port=unused_port();origin='http://127.0.0.1:'+str(port)
        oldenv=dict(os.environ);oldenv['PYTHONPATH']=str(delivery)
        process=subprocess.Popen([sys.executable,'-c',"import uvicorn;from server.app import create_app;uvicorn.run(create_app('postgresql',"+repr(origin)+",False),host='127.0.0.1',port="+str(port)+",log_level='error')"],cwd=delivery,env=oldenv,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        try:
            for _ in range(100):
                try:
                    health=httpx.get(origin+'/api/health').json()
                    if health.get('status')=='ok':break
                except httpx.HTTPError:pass
                time.sleep(.2)
            else:raise AssertionError('Previous accepted code failed to start')
            with httpx.Client(base_url=origin,headers={'Origin':origin}) as client:
                response=client.post('/api/login',json={'username':'manager','password':accounts['manager']['password']})
                assert response.status_code==200
                assert client.get('/api/state').status_code==200
            with psycopg.connect(pg['source']['admin']) as con:
                assert con.execute("select count(*) from ksu.decision_records where data::jsonb->>'document'='DEMO-ROLLBACK'").fetchone()[0]==1
                assert con.execute('select ksu.statement_bindings()').fetchone()[0]=={'owner':'manager','editor':'inspector'}
        finally:process.terminate();process.wait(timeout=20)
        (root/'report.json').write_text(json.dumps({'passed':True,'postgresql':17,'independent_restore_tables':16,'real_powershell_local_git_rollback':True,'unpublished_cancel_no_policy_ddl':True,'published_rollback_preserves_all_16_tables_functions_bindings':True,'accepted_code_started_and_logged_in':True,'transport_note':'local subprocess for policy CLI, no Amvera transport tested','production_accessed':False},indent=2))
        print('PASS: real PG17 backup/restore, PowerShell code rollback/cancel/retry, all source data/policies/bindings retained, accepted PR52 started and logged in')
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--output',required=True);run(p.parse_args().output)
