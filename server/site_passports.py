"""Explicit owner policy upgrade/rollback; business JSON and all 16 tables stay untouched."""
from .database import ROOT
from .pg_transport import connect,validate_transport
from .pg_admin import fingerprints,grant_runtime,grant_backup


def change_policies(dsn,rollback=False):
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
