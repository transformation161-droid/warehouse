"""Offline PostgreSQL administration. No deployment/platform calls or automatic cutover."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import shutil
import tempfile

import psycopg
from psycopg import sql
from .database import ROOT,Database
from .maintenance import snapshot_database
from .pg_transport import validate_transport,connect

LEGACY_TABLES=('users','user_sites','records','audit','mutations','media','imports','decision_records')
from .decision_version_schema import TABLES as VERSION_TABLES,schema as version_schema
from .offline_schema import TABLES as OFFLINE_TABLES,KEYS as OFFLINE_KEYS,schema as offline_schema
V2_TABLES=LEGACY_TABLES+VERSION_TABLES
TABLES=V2_TABLES+OFFLINE_TABLES
SCHEMA_VERSION=4
KEYS={'users':'id','user_sites':'user_id,site_id','records':'collection,id','audit':'seq','mutations':'user_id,id','media':'id','imports':'hash','decision_records':'id','decision_documents':'id','decision_versions':'id','decision_entries':'record_id','decision_retirements':'record_id'}
KEYS.update(OFFLINE_KEYS)


def tables_for_version(version):
    return {1:LEGACY_TABLES,2:V2_TABLES,3:TABLES,4:TABLES}[version]


def canonical(row):
    # JSON text is intentionally preserved byte for byte, not reparsed/reformatted.
    return json.dumps([{'bytes':hashlib.sha256(bytes(v)).hexdigest(),'length':len(v)} if isinstance(v,(bytes,bytearray,memoryview)) else v for v in row],ensure_ascii=False,separators=(',',':')).encode()


def fingerprints(connection,postgres=False,tables=None):
    # Shared by dump, independent restore, current-backup verification and policy
    # transactions. Keep canonical bytes/order/fetch sizes identical everywhere.
    result={}
    for table in tables or TABLES:
        order=KEYS[table]
        if postgres and table!='audit':order=','.join(column+' COLLATE "C"' for column in order.split(','))
        query='select * from '+('ksu.' if postgres else '')+table+' order by '+order
        cursor=None
        try:
            if postgres:
                cursor=connection.cursor(name='verify_'+table)
                cursor.itersize=1 if table in ('media','imports') else 64
                cursor.execute(query)
            else:cursor=connection.execute(query)
            digest=hashlib.sha256();count=0
            for row in cursor:
                digest.update(canonical(row));digest.update(b'\n');count+=1
        except BaseException:
            # Preserve the original SQLSTATE even if a failed socket prevents
            # closing its portal. The caller rolls back/closes the connection.
            if cursor is not None:
                try:cursor.close()
                except Exception:pass
            raise
        else:cursor.close()
        result[table]={'count':count,'sha256':digest.hexdigest()}
    return result

def grant_runtime(connection,role):
    ident=sql.Identifier(role)
    properties=connection.execute('select rolsuper,rolbypassrls,rolinherit,rolcreatedb,rolcreaterole,rolreplication from pg_roles where rolname=%s',(role,)).fetchone()
    if not properties or any(properties):raise ValueError('Runtime role must exist: NOSUPERUSER NOBYPASSRLS NOINHERIT')
    if connection.execute('select exists(select 1 from pg_auth_members m join pg_roles r on r.oid=m.member where r.rolname=%s)',(role,)).fetchone()[0]:raise ValueError('Runtime must not inherit or SET ROLE to other roles')
    # --no-acl restore otherwise recreates functions with PostgreSQL's PUBLIC EXECUTE
    # defaults. Restore the same closed boundary as the source schema before granting.
    connection.execute('REVOKE ALL ON SCHEMA ksu FROM PUBLIC')
    connection.execute('REVOKE ALL ON ALL TABLES IN SCHEMA ksu FROM PUBLIC')
    connection.execute('REVOKE ALL ON ALL FUNCTIONS IN SCHEMA ksu FROM PUBLIC')
    connection.execute('ALTER DEFAULT PRIVILEGES IN SCHEMA ksu REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC')
    connection.execute(sql.SQL('REVOKE ALL ON ALL TABLES IN SCHEMA ksu FROM {}').format(ident))
    connection.execute(sql.SQL('GRANT USAGE ON SCHEMA ksu TO {}').format(ident))
    connection.execute(sql.SQL('GRANT SELECT ON ALL TABLES IN SCHEMA ksu TO {}').format(ident))
    connection.execute(sql.SQL('GRANT INSERT,UPDATE ON ksu.records TO {}').format(ident))
    connection.execute(sql.SQL('GRANT INSERT ON ksu.media,ksu.imports,ksu.decision_records,ksu.mutations TO {}').format(ident))
    connection.execute(sql.SQL('GRANT INSERT ON ksu.decision_documents,ksu.decision_versions,ksu.decision_entries,ksu.decision_retirements TO {}').format(ident))
    connection.execute(sql.SQL('GRANT INSERT ON ksu.checklist_versions,ksu.operation_receipts,ksu.media_keys,ksu.offline_packages TO {}').format(ident))
    connection.execute(sql.SQL('GRANT INSERT,UPDATE,DELETE ON ksu.sessions,ksu.attempts TO {}').format(ident))
    for function in ('actor_id()','actor_role()','accessible(text)','json_extract(text,text)','import_exists(text)','import_styles(text)','state_revision()','import_created_at(text)','viewer_records()','viewer_media_links()','viewer_media(text,boolean)','viewer_read_version()'):
        connection.execute(sql.SQL('GRANT EXECUTE ON FUNCTION ksu.'+function+' TO {}').format(ident))
    if connection.execute("select to_regprocedure('ksu.site_passport_version()')").fetchone()[0] is not None:
        connection.execute(sql.SQL('GRANT EXECUTE ON FUNCTION ksu.site_passport_version() TO {}').format(ident))
    if connection.execute("select to_regprocedure('ksu.statement_access_version()')").fetchone()[0] is not None:
        for function in ('statement_bindings()','statement_can_edit()','statement_is_owner()','statement_access_version()','statement_was_deleted(text,text)','statement_row_identity(text)'):
            connection.execute(sql.SQL('GRANT EXECUTE ON FUNCTION ksu.'+function+' TO {}').format(ident))
    # A restored PR40 database includes this feature marker in pg_dump. The
    # restore path revokes PUBLIC function EXECUTE, then must restore the
    # runtime-specific grant; older v4 backups may not contain the marker.
    if connection.execute("select to_regprocedure('ksu.inventory_count_version()')").fetchone()[0] is not None:
        connection.execute(sql.SQL('GRANT EXECUTE ON FUNCTION ksu.inventory_count_version() TO {}').format(ident))


def grant_backup(connection,role):
    ident=sql.Identifier(role)
    properties=connection.execute('select rolsuper,rolbypassrls,rolcreatedb,rolcreaterole,rolinherit,rolreplication from pg_roles where rolname=%s',(role,)).fetchone()
    if not properties or any(properties[i] for i in (0,2,3,4,5)):raise ValueError('Backup role must have no administrator/inherited/replication permissions')
    if connection.execute('select exists(select 1 from pg_auth_members where member=(select oid from pg_roles where rolname=%s))',(role,)).fetchone()[0]:raise ValueError('Backup memberships forbidden')
    connection.execute(sql.SQL('REVOKE ALL ON ALL TABLES IN SCHEMA ksu FROM {}').format(ident))
    connection.execute(sql.SQL('GRANT USAGE ON SCHEMA ksu TO {}').format(ident))
    connection.execute(sql.SQL('GRANT SELECT ON ALL TABLES IN SCHEMA ksu TO {}').format(ident))
    connection.execute(sql.SQL('GRANT SELECT ON ALL SEQUENCES IN SCHEMA ksu TO {}').format(ident))
    if not properties[1]:
        # Managed production uses NOBYPASSRLS: allow only this role's SELECT through
        # explicit policies, with no cluster-wide RLS bypass or data mutation rights.
        for (table,) in connection.execute("select relname from pg_class where relnamespace='ksu'::regnamespace and relrowsecurity"):
            connection.execute(sql.SQL('DROP POLICY IF EXISTS managed_backup_read ON ksu.{}').format(sql.Identifier(table)))
            connection.execute(sql.SQL('CREATE POLICY managed_backup_read ON ksu.{} FOR SELECT TO {} USING(true)').format(sql.Identifier(table),ident))
        for function in ('actor_id()','actor_role()','accessible(text)'):
            connection.execute(sql.SQL('GRANT EXECUTE ON FUNCTION ksu.'+function+' TO {}').format(ident))


def upgrade_schema(connection):
    connection.execute('select pg_advisory_xact_lock(170009)')
    connection.execute("set local search_path='ksu','pg_catalog'")
    version=connection.execute('select max(version) from ksu.schema_version').fetchone()[0]
    if version==1:
        connection.execute(version_schema(True));version=2
    if version==2:
        connection.execute(offline_schema(True));version=3
    if version==3:
        from .viewer_schema import postgres
        connection.execute(postgres());version=4
    if version!=SCHEMA_VERSION:raise ValueError('Unsupported schema version')
    from .viewer_schema import read_functions
    connection.execute(read_functions())
    connection.execute((ROOT/'server/postgres/006_site_passports.sql').read_text())
    from .statement_policy import apply as writeoff_policy
    writeoff_policy(connection)


def upgrade(dsn,role,backup_role=None):
    validate_transport(dsn)
    with connect(dsn) as connection:
        before=fingerprints(connection,True,LEGACY_TABLES)
        upgrade_schema(connection)
        if fingerprints(connection,True,LEGACY_TABLES)!=before:raise ValueError('Existing business data changed during upgrade')
        grant_runtime(connection,role)
        if backup_role:grant_backup(connection,backup_role)
        return {'schema_version':SCHEMA_VERSION,'existing_data_preserved':True,'tables':fingerprints(connection,True)}


def initialize(dsn,role,backup_role=None):
    validate_transport(dsn)
    with connect(dsn) as connection:
        if connection.execute("select to_regnamespace('ksu')").fetchone()[0]:raise ValueError('Destination schema exists; refusing overwrite')
        connection.execute((ROOT/'server/postgres/001_initial.sql').read_text())
        upgrade_schema(connection)
        grant_runtime(connection,role)
        if backup_role:grant_backup(connection,backup_role)


def migrate_sqlite(source,dsn,standalone=False):
    """Read-only SQLite snapshot; one transaction into a verified empty target schema."""
    validate_transport(dsn)
    with tempfile.TemporaryDirectory(prefix='.ksu-migrate-',dir=os.getenv('KSU_PG_MIGRATION_DIR',str(Path(source).resolve().parent))) as directory:
        snapshot=Path(directory)/'synthetic-or-approved-source.sqlite3'
        if standalone:
            # Explicit closed standalone-copy contract only. Never use this path for live SQLite.
            source_path=Path(source).resolve(strict=True)
            if any(Path(str(source_path)+suffix).exists() for suffix in ('-wal','-shm','-journal')):
                raise ValueError('Standalone source must not have journal sidecars')
            if source_path.stat().st_size>int(os.getenv('KSU_DB_MAX_BYTES','268435456')):
                raise ValueError('Source exceeds the established SQLite cap')
            writable_source=Path(directory)/'standalone-input.sqlite3'
            descriptor=os.open(writable_source,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
            with source_path.open('rb') as incoming,os.fdopen(descriptor,'wb') as outgoing:
                shutil.copyfileobj(incoming,outgoing,1024*1024)
            # WAL/shm may be created only beside this disposable private byte copy.
            snapshot_database(writable_source,snapshot)
        else:
            snapshot_database(source,snapshot)
        if snapshot.stat().st_size>int(os.getenv('KSU_DB_MAX_BYTES','268435456')):raise ValueError('Source exceeds the established SQLite cap')
        from .viewer_schema import upgrade_users_copy
        upgrade_users_copy(snapshot)
        Database(snapshot)  # Upgrade only the private copy, never the source pilot.
        with closing(sqlite3.connect(snapshot)) as old,connect(dsn) as target:
            known=set(TABLES)|{'sessions','attempts','sqlite_sequence'}
            if {r[0] for r in old.execute("select name from sqlite_master where type='table'")}-known:raise ValueError('Unsupported source tables; refusing to omit data')
            expected=fingerprints(old)
            target.execute('select pg_advisory_xact_lock(170009)')
            if target.execute('select coalesce(max(version),0) from ksu.schema_version').fetchone()[0]!=SCHEMA_VERSION:raise ValueError('Unsupported target schema version')
            for table in TABLES+('sessions','attempts'):
                if target.execute(sql.SQL('select exists(select 1 from ksu.{})').format(sql.Identifier(table))).fetchone()[0]:
                    raise ValueError('Destination is not empty; migration cancelled')
            for table in TABLES:
                target.execute(sql.SQL('ALTER TABLE ksu.{} DISABLE TRIGGER USER').format(sql.Identifier(table)))
            for table in TABLES:
                with target.cursor().copy(sql.SQL('COPY ksu.{} FROM STDIN').format(sql.Identifier(table))) as copy:
                    for row in old.execute('select * from '+table):copy.write_row(tuple(row))
            target.execute('SET CONSTRAINTS ALL IMMEDIATE')
            target.execute("select setval(pg_get_serial_sequence('ksu.audit','seq'),coalesce(max(seq),1),max(seq) is not null) from ksu.audit")
            for table in TABLES:
                target.execute(sql.SQL('ALTER TABLE ksu.{} ENABLE TRIGGER USER').format(sql.Identifier(table)))
            maximum=int(os.getenv('KSU_PG_DATABASE_MAX_BYTES',os.getenv('KSU_DB_MAX_BYTES','268435456')))
            if maximum<=0 or target.execute('select pg_database_size(current_database())').fetchone()[0]>maximum:raise ValueError('Destination exceeds the established database cap')
            actual=fingerprints(target,True)
            if actual!=expected:raise ValueError('Migration checksums differ; transaction rolled back: '+','.join(k for k in expected if expected[k]!=actual[k]))
            return {'tables':actual,'sessions_revoked':True,'source_read_only':True}


def provision_roles(dsn,runtime_role,backup_role=None):
    validate_transport(dsn)
    password=os.environ['KSU_PG_RUNTIME_PASSWORD']
    if len(password)<20:raise ValueError('Use a generated service password of at least 20 characters')
    with connect(dsn) as connection:
        connection.execute(sql.SQL('CREATE ROLE {} LOGIN NOSUPERUSER NOINHERIT NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION PASSWORD {}').format(sql.Identifier(runtime_role),sql.Literal(password)))
        if backup_role:
            backup_password=os.environ['KSU_PG_BACKUP_PASSWORD']
            if len(backup_password)<20:raise ValueError('Use a generated backup service password')
            connection.execute(sql.SQL('CREATE ROLE {} LOGIN NOSUPERUSER NOINHERIT NOCREATEDB NOCREATEROLE NOREPLICATION BYPASSRLS PASSWORD {}').format(sql.Identifier(backup_role),sql.Literal(backup_password)))


def main():
    import argparse
    parser=argparse.ArgumentParser(description='Offline PostgreSQL tools; credentials only via environment')
    sub=parser.add_subparsers(dest='command',required=True)
    provision=sub.add_parser('provision-roles');provision.add_argument('--runtime-role',required=True);provision.add_argument('--backup-role')
    init=sub.add_parser('init');init.add_argument('--runtime-role',required=True);init.add_argument('--backup-role')
    update=sub.add_parser('upgrade');update.add_argument('--runtime-role',required=True);update.add_argument('--backup-role')
    migrate=sub.add_parser('migrate-sqlite');migrate.add_argument('source');migrate.add_argument('--standalone',action='store_true',help='Closed independent SQLite file only; stage bytes privately before SQLite opens it')
    backup=sub.add_parser('backup');backup.add_argument('destination')
    restore=sub.add_parser('restore');restore.add_argument('source');restore.add_argument('--runtime-role',required=True);restore.add_argument('--backup-role')
    args=parser.parse_args()
    try:
        dsn=os.environ['KSU_PG_ADMIN_DSN']
        if args.command=='provision-roles':provision_roles(dsn,args.runtime_role,args.backup_role);result={'roles_created':True}
        elif args.command=='init':initialize(dsn,args.runtime_role,args.backup_role);result={'schema_version':SCHEMA_VERSION}
        elif args.command=='upgrade':result=upgrade(dsn,args.runtime_role,args.backup_role)
        elif args.command=='migrate-sqlite':result=migrate_sqlite(args.source,dsn,standalone=args.standalone)
        elif args.command=='backup':
            from .pg_backup import backup_database
            result=backup_database(os.environ.get('KSU_PG_BACKUP_DSN',dsn),args.destination)
        else:
            from .pg_backup import restore_database
            result=restore_database(args.source,dsn,args.runtime_role,args.backup_role)
        print(json.dumps(result,ensure_ascii=False,indent=2))
    except Exception as error:
        # Driver/tool errors can contain DSNs/passwords: never echo them from CLI.
        parser.exit(1,'PostgreSQL operation failed: '+type(error).__name__+'. Destination must be inspected locally.\n')


if __name__=='__main__':main()
