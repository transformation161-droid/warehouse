"""Explicit owner policy upgrade/rollback; business JSON and all 16 tables stay untouched."""
from .database import ROOT
from .pg_transport import connect,validate_transport
from .pg_admin import fingerprints,grant_runtime,grant_backup


def verified_proof(path):
    import json,time
    from pathlib import Path
    from .pg_backup import BackupError
    from .pg_admin import TABLES
    if not path:raise BackupError('Use the fresh independent restore.json from Invoke-OwnerRelease Backup.', 'PG_SITE_POLICY_BACKUP_REQUIRED')
    report=Path(path)
    age=time.time()-report.stat().st_mtime
    if not 0<=age<=3600:raise BackupError('Create a fresh backup and independent restore.', 'PG_SITE_POLICY_BACKUP_STALE')
    value=json.loads(report.read_text(encoding='utf-8-sig'))
    if value.get('verified') is not True or value.get('sessions_revoked') is not True or set(value.get('tables',{}))!=set(TABLES):
        raise BackupError('Complete independent restore proof required.', 'PG_SITE_POLICY_BACKUP_REQUIRED')
    return value


def change_policies(dsn,rollback=False,proof=None):
    validate_transport(dsn)
    with connect(dsn,connect_timeout=10) as con:
        con.execute("set local search_path=ksu,pg_catalog")
        con.execute('select pg_advisory_xact_lock(170009)')
        owner=con.execute("select pg_get_userbyid(nspowner)=current_user from pg_namespace where nspname='ksu'").fetchone()
        if not owner or not owner[0] or con.execute('select current_user').fetchone()[0]!='ksu_admin':
            raise ValueError('Dedicated schema owner required for policy change')
        if con.execute('select max(version) from schema_version').fetchone()[0]!=4:raise ValueError('Schema v4 required')
        installed=con.execute("select to_regprocedure('ksu.site_passport_version()')").fetchone()[0] is not None
        if installed and con.execute('select site_passport_version()').fetchone()[0]!=1:raise ValueError('Unknown policy version')
        if rollback and not installed:raise ValueError('Passport policies are not installed')
        before=fingerprints(con,True)
        if proof is not None and proof['tables']!=before:
            from .pg_backup import BackupError
            raise BackupError('The verified backup no longer matches current data.', 'PG_SITE_POLICY_BACKUP_NOT_CURRENT')
        path='006_site_passports_rollback.sql' if rollback else '006_site_passports.sql'
        con.execute((ROOT/'server/postgres'/path).read_text())
        if not rollback:
            from .viewer_schema import read_functions
            con.execute(read_functions())
        grant_runtime(con,'ksu_runtime');grant_backup(con,'ksu_backup')
        after=fingerprints(con,True)
        if before!=after:raise ValueError('Business data changed; policy transaction aborted')
        return {'policy_version':0 if rollback else 1,'business_tables_verified':len(before),
                'business_data_unchanged':True,'tables':after,'deployment_performed':False}
