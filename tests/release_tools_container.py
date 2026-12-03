"""Real protected Linux Docker/PG17 execution of both PowerShell owner scripts."""
import argparse
import base64
import io
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import tempfile
import zipfile
from uuid import uuid4

from fastapi.testclient import TestClient
from PIL import Image
import psycopg
from psycopg.conninfo import conninfo_to_dict,make_conninfo
from server.pg_admin import fingerprints
from tests.writeoff_environment import pilot
from tests.pg_environment import docker


def run(image,output):
    output=Path(output);output.parent.mkdir(parents=True,exist_ok=True)
    with pilot() as (app,accounts,pg),tempfile.TemporaryDirectory(prefix='ksu-release-private-config-') as folder:
        root=Path(folder);root.chmod(0o755)  # Only synthetic config; CA is public, env remains 0600.
        shutil.copyfile(pg['pki']/'cert.pem',root/'cert.pem');(root/'cert.pem').chmod(0o644)
        info=conninfo_to_dict(pg['source']['backup'])
        info.update(host='localhost',port='5432',sslrootcert='/config/cert.pem')
        dsn=make_conninfo(**info)
        env=root/'backup.env';env.write_text('KSU_PG_TRANSPORT_PROFILE=verify-full\nKSU_PG_BACKUP_DSN='+dsn+'\n');env.chmod(0o600)
        # Preserve accounts/password hashes, question snapshots, media, receipts and audit.
        with TestClient(app,headers={'Origin':'http://testserver'}) as client:
            response=client.post('/api/login',json={'username':'inspector','password':accounts['inspector']['password']})
            assert response.status_code==200
            client.headers['X-CSRF-Token']=response.json()['csrf']
            photo=io.BytesIO();Image.new('RGB',(16,16),'blue').save(photo,format='PNG')
            media=client.post('/api/media',json={'siteId':'s1','content':base64.b64encode(photo.getvalue()).decode()})
            assert media.status_code==200,media.status_code
            state=client.get('/api/state').json()
            results=[{'questionId':q['id'],'status':'ok'} for q in state['questions']]
            results[0].update(status='fail',comment='ДЕМО · Фото и история',photo=media.json()['url'])
            inspection={'collection':'inspections','id':'synthetic-release-act','expectedVersion':0,'data':{
                'siteId':'s1','date':'2026-12-03','inspector':'ДЕМО','results':results}}
            finding={'collection':'findings','id':'synthetic-release-finding','expectedVersion':0,'data':{
                'siteId':'s1','title':'ДЕМО · Сохранность при restore','inspectionId':inspection['id'],
                'questionId':results[0]['questionId'],'photo':media.json()['url']}}
            changed=client.post('/api/changes',json={'mutationId':uuid4().hex,'changes':[inspection,finding]})
            assert changed.status_code==200,changed.status_code
        with psycopg.connect(pg['source']['admin']) as con:
            con.execute('set transaction isolation level repeatable read read only')
            before=fingerprints(con,True)
        # Reproduce the temp failure under an actually read-only root filesystem.
        negative=docker('run','--rm','--pull','never','--network','none','--read-only','--cap-drop','ALL','--security-opt','no-new-privileges',
            '--env-file',str(env),'-e','TMPDIR=/missing','--mount',f'type=bind,src={root},dst=/config,readonly',
            '--entrypoint','python',image,'-c',"import os\nfrom server.pg_backup import run_tool, BackupError\ntry:\n run_tool('pg_restore',['--version'],os.environ['KSU_PG_BACKUP_DSN'])\nexcept BackupError as error:\n raise SystemExit(error.code+': '+str(error))",
            check=False,capture_output=True,text=True)
        assert negative.returncode!=0 and 'PG_TEMP_UNAVAILABLE' in negative.stderr
        command=['pwsh','-NoProfile','-File','tests/release_backup_container.ps1','-SourceContainer',pg['network']+'-source',
                 '-EnvFile',str(env),'-BackupOutput',str(root/'backup'),'-RestoreOutput',str(root/'restore'),'-Image',image]
        result=subprocess.run(command,capture_output=True,text=True,timeout=240)
        text=result.stdout+result.stderr+negative.stdout+negative.stderr
        secrets=[dsn,info['password'],*[a['password'] for a in accounts.values()]]
        for private_env in (root/'restore').glob('*.env'):
            for line in private_env.read_text().splitlines():
                key,_,value=line.partition('=')
                if key=='POSTGRES_PASSWORD':secrets.append(value)
                if key.endswith('_DSN'):
                    secrets.append(value)
                    password=conninfo_to_dict(value).get('password')
                    if password:secrets.append(password)
        assert not any(secret in text for secret in secrets),'Secret leaked in subprocess diagnostics'
        if result.returncode:
            # Show only fixed diagnostics, never the source env or backup.
            safe=result.stdout+result.stderr
            for secret in secrets:safe=safe.replace(secret,'<redacted>')
            safe=re.sub(r'(?i)password=[^\s\r\n]+','password=<redacted>',safe)
            safe=re.sub(r'(?im)^KSU_[A-Z_]*DSN=.*$','DSN=<redacted>',safe)
            raise AssertionError('PowerShell owner-script container test failed; sanitized diagnostics: '+safe[-5000:])
        proof=json.loads((root/'restore/restore.json').read_text())
        assert proof['verified'] and proof['sessions_revoked']
        assert proof['tables']==before and len(proof['tables'])==16
        with psycopg.connect(pg['source']['admin']) as con:
            con.execute('set transaction isolation level repeatable read read only')
            assert fingerprints(con,True)==before
        manifest=root/'manifest.json'
        with zipfile.ZipFile(root/'backup/backup.ksubackup') as archive:manifest.write_bytes(archive.read('manifest.json'))
        manifest.chmod(0o644)  # Synthetic table fingerprints only; readable in the read-only input mount.
        verify=['pwsh','-NoProfile','-File','tests/release_backup_container.ps1','-SourceContainer',pg['network']+'-source',
                '-EnvFile',str(env),'-Image',image,'-VerifyOnly','-VerifyReport',str(manifest)]
        current=subprocess.run([*verify,'-VerifyOutput',str(root/'current-check')],capture_output=True,text=True,timeout=90)
        assert current.returncode==0,'Read-only current-backup check failed on unchanged synthetic PG'
        with TestClient(app,headers={'Origin':'http://testserver'}) as client:
            response=client.post('/api/login',json={'username':'manager','password':accounts['manager']['password']})
            assert response.status_code==200
            client.headers['X-CSRF-Token']=response.json()['csrf']
            written=client.post('/api/changes',json={'mutationId':uuid4().hex,'changes':[{
                'collection':'findings','id':'synthetic-after-backup','expectedVersion':0,
                'data':{'siteId':'s1','title':'DEMO write after verified backup'}}]})
            assert written.status_code==200
        with psycopg.connect(pg['source']['admin']) as con:
            con.execute('set transaction isolation level repeatable read read only');after_write=fingerprints(con,True)
        changed=subprocess.run([*verify,'-VerifyOutput',str(root/'changed-check')],capture_output=True,text=True,timeout=90)
        assert changed.returncode!=0 and 'PG_BACKUP_NOT_CURRENT' in changed.stdout+changed.stderr
        with psycopg.connect(pg['source']['admin']) as con:
            con.execute('set transaction isolation level repeatable read read only');assert fingerprints(con,True)==after_write
        combined=current.stdout+current.stderr+changed.stdout+changed.stderr
        assert not any(secret in combined for secret in secrets),'Secret leaked in verification diagnostics'
        report={'pg17_backup_and_independent_restore':True,'actual_powershell_scripts':True,'all_16_fingerprints_match':True,
                'source_unchanged_by_backup_restore':True,'detects_writes_after_backup':True,'readonly_temp_failure_reproduced':True,'safe_diagnostic_verified':True,
                'secrets_in_logs':False,'native_windows_docker_tested':False,
                'test_network_adapter':'backup client shares only disposable source-container network',
                'restore_network':'independent new local PG17 container, no published ports',
                'business_data':'synthetic only'}
        output.write_text(json.dumps(report,indent=2)+'\n')
        return report


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--image',required=True);parser.add_argument('--output',required=True)
    args=parser.parse_args();print(json.dumps(run(args.image,args.output)))
