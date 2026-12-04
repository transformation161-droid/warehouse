"""Explicit, atomic site-policy maintenance; no provider calls or business-row writes."""
import hashlib
import json
from pathlib import Path
import time

from psycopg import sql
from .database import ROOT
from .pg_transport import connect,validate_transport,session_transport,profile
from .pg_admin import TABLES,fingerprints,grant_runtime,grant_backup
from .pg_backup import BackupError,validate_schema
from .pg_operations import Trace,PolicyFailure

FUNCTIONS=('accessible','record_guard','site_passport_version','viewer_records','viewer_media_links','viewer_media','viewer_read_version')
CORE=('accessible','record_guard','site_passport_version')
TIMEOUT_CAPS={'lock_timeout':5000,'statement_timeout':120000,'idle_in_transaction_session_timeout':60000,'transaction_timeout':300000}


def verified_proof(path):
    if not path:raise BackupError('Use the fresh independent restore.json from Invoke-OwnerRelease Backup.', 'PG_SITE_POLICY_BACKUP_REQUIRED')
    report=Path(path);age=time.time()-report.stat().st_mtime
    if not 0<=age<=3600:raise BackupError('Create a fresh backup and independent restore.', 'PG_SITE_POLICY_BACKUP_STALE')
    value=json.loads(report.read_text(encoding='utf-8-sig'))
    if value.get('verified') is not True or value.get('sessions_revoked') is not True or set(value.get('tables',{}))!=set(TABLES):
        raise BackupError('Complete independent restore proof required.', 'PG_SITE_POLICY_BACKUP_REQUIRED')
    return value


def policy_state(con):
    """Known source/function and RLS expression hashes, never execute a marker blindly."""
    from .site_policy_contract import CONTRACTS
    functions={};attributes_ok=True
    for name in FUNCTIONS:
        row=con.execute("""select p.prosrc,p.prosecdef,p.provolatile,p.proconfig,pg_get_userbyid(p.proowner),l.lanname
            from pg_proc p join pg_language l on l.oid=p.prolang where p.pronamespace='ksu'::regnamespace and p.proname=%s""",(name,)).fetchone()
        functions[name]=hashlib.sha256(row[0].strip().encode()).hexdigest() if row else None
        if row:
            security=name in ('accessible','viewer_records','viewer_media_links','viewer_media')
            volatility='s' if security else 'v' if name=='record_guard' else 'i'
            configs=[v.replace(' ','') for v in row[3] or []]
            attributes_ok &= (row[1]==security and row[2]==volatility and row[4]=='ksu_admin' and
                              row[5]==('plpgsql' if name=='record_guard' else 'sql') and
                              configs==(['search_path=ksu,pg_catalog'] if security or name=='record_guard' else []))
    policies={}
    for name,qual,check,permissive,command in con.execute("""select polname,pg_get_expr(polqual,polrelid),pg_get_expr(polwithcheck,polrelid),polpermissive,polcmd
      from pg_policy where (polrelid='ksu.records'::regclass and polname='records_update')
      or (polrelid='ksu.audit'::regclass and polname='audit_read') order by polname"""):
        policies[name]=hashlib.sha256(json.dumps([qual,check,permissive,command],separators=(',',':')).encode()).hexdigest()
    inventory=con.execute("select to_regprocedure('ksu.inventory_count_version()') is not null").fetchone()[0]
    state='drift';privacy=all(any(functions[name]==contract['functions'][name] for contract in CONTRACTS.values())
                              for name in FUNCTIONS if name not in CORE)
    for candidate in ('legacy','installed'):
        wanted=CONTRACTS[candidate+('-inventory' if inventory else '-no-inventory')]
        if attributes_ok and privacy and all(functions[name]==wanted['functions'][name] for name in CORE) and policies==wanted['policies']:
            state=candidate
    return {'state':state,'inventory_capability':inventory,'functions':functions,'policies':policies,'attributes_verified':bool(attributes_ok),'privacy_verified':privacy}


def _open(dsn,trace,role,readonly):
    with trace.step('connect.'+role):
        info=validate_transport(dsn,managed=True)
        trace.report['profile']=profile()
        if role not in ('admin','backup') or info['user']!='ksu_'+role:
            raise PolicyFailure('PG_SITE_ROLE_REQUIRED','connect.'+role,reason='DEDICATED_ROLE_REQUIRED')
        # Same transport, cursor implementation and preparation default as backup.
        # Configure guards in autocommit BEFORE opening an explicit transaction:
        # a dead client during setup must not leave an unbounded idle transaction.
        con=connect(dsn,connect_timeout=10,application_name='ksu-site-policy-v2',autocommit=True)
    try:
        with trace.step('session'):
            original=dict(con.execute("select name,setting::bigint from pg_settings where name=any(%s)",(list(TIMEOUT_CAPS),)).fetchall())
            effective={name:min(value,original[name]) if original[name]>0 else value for name,value in TIMEOUT_CAPS.items()}
            trace.report.update(server_version=con.info.server_version,timeouts={'inherited_ms':original,'effective_ms':effective},
                connection_identity=hashlib.sha256(json.dumps([info.get('host'),info.get('port','5432'),info['dbname'],trace.report.get('profile')],separators=(',',':')).encode()).hexdigest())
            if con.info.server_version<170000 or con.info.server_version>=180000:
                raise PolicyFailure('PG_SITE_VERSION_UNSUPPORTED','session',reason='POSTGRESQL_17_REQUIRED')
            if effective['transaction_timeout']<30000 or effective['idle_in_transaction_session_timeout']<5000 or effective['statement_timeout']<1000:
                raise PolicyFailure('PG_SITE_TIMEOUT_BUDGET','session',reason='INHERITED_MAINTENANCE_BUDGET_TOO_SMALL')
            # These affect only this short-lived connection, never role/database
            # settings. Existing positive provider/role limits are not increased.
            for name,value in effective.items():con.execute('select set_config(%s,%s,false)',(name,str(value)))
            con.execute('begin isolation level repeatable read read only' if readonly else 'begin isolation level read committed')
            con.execute('set local search_path=ksu,pg_catalog')
            trace.report['transport']=session_transport(con)
        return con
    except BaseException:
        try:con.rollback()
        except Exception:pass
        con.close();raise

def _capabilities(con,trace,role):
    from .managed_pg import role_properties
    with trace.step('privileges'):
        for name in ('ksu_admin','ksu_runtime','ksu_backup'):
            with trace.step('privileges.'+name):
                try:role_properties(con,name)
                except ValueError:raise PolicyFailure('PG_SITE_ROLE_PRIVILEGES','privileges.'+name,reason='UNSAFE_ROLE_PROPERTIES') from None
        validate_schema(con)
        if con.execute("select pg_is_in_recovery() or (%s='admin' and current_setting('default_transaction_read_only')::boolean)",(role,)).fetchone()[0]:
            raise PolicyFailure('PG_SITE_READ_ONLY_TARGET','privileges',reason='WRITABLE_PRIMARY_REQUIRED')
        if con.execute("select pg_get_userbyid(nspowner) from pg_namespace where nspname='ksu'").fetchone()[0]!='ksu_admin':
            raise PolicyFailure('PG_SITE_OWNERSHIP_REQUIRED','privileges',reason='SCHEMA_OWNER_MISMATCH')
        if con.execute("select exists(select 1 from pg_class where relnamespace='ksu'::regnamespace and relowner<>(select oid from pg_roles where rolname='ksu_admin'))").fetchone()[0]:
            raise PolicyFailure('PG_SITE_OWNERSHIP_REQUIRED','privileges',reason='OBJECT_OWNER_MISMATCH')
        for name in ('ksu_runtime','ksu_backup'):
            if con.execute("select has_schema_privilege(%s,'ksu','CREATE') or has_schema_privilege(%s,'public','CREATE')",(name,name)).fetchone()[0]:
                raise PolicyFailure('PG_SITE_SERVICE_PRIVILEGES','privileges',reason='SERVICE_DDL_RIGHTS')
        for table in TABLES:
            if not con.execute("select has_table_privilege('ksu_backup',%s,'SELECT')",('ksu.'+table,)).fetchone()[0]:
                raise PolicyFailure('PG_SITE_SERVICE_PRIVILEGES','privileges',reason='BACKUP_SELECT_MISSING')
            if con.execute("select has_table_privilege('ksu_backup',%s,'INSERT,UPDATE,DELETE,TRUNCATE,TRIGGER,REFERENCES')",('ksu.'+table,)).fetchone()[0]:
                raise PolicyFailure('PG_SITE_SERVICE_PRIVILEGES','privileges',reason='BACKUP_NOT_READ_ONLY')
            if con.execute("select has_table_privilege('ksu_runtime',%s,'DELETE,TRUNCATE')",('ksu.'+table,)).fetchone()[0]:
                raise PolicyFailure('PG_SITE_SERVICE_PRIVILEGES','privileges',reason='RUNTIME_DELETE_RIGHTS')
        if con.execute("select has_table_privilege('ksu_runtime','ksu.users','INSERT,UPDATE') or has_table_privilege('ksu_runtime','ksu.user_sites','INSERT,UPDATE')").fetchone()[0]:
            raise PolicyFailure('PG_SITE_SERVICE_PRIVILEGES','privileges',reason='RUNTIME_USER_ADMIN_RIGHTS')
        if con.execute("select count(*) from pg_policy where polname='viewer_restriction' and not polpermissive and polrelid in(select oid from pg_class where relnamespace='ksu'::regnamespace)").fetchone()[0]!=15:
            raise PolicyFailure('PG_SITE_VIEWER_PROTECTION','privileges',reason='VIEWER_RESTRICTIONS_INCOMPLETE')
        trace.report['role']=role


def _state(con,trace,stage):
    with trace.step(stage):
        state=policy_state(con);trace.report['policy_state']=state['state'];trace.report['policy_catalog']=state
        trace.report['policy_state_scope']='in_transaction' if stage=='state.in_transaction' else 'observed_catalog'
        if state['state']=='drift':raise PolicyFailure('PG_SITE_POLICY_DRIFT',stage,reason='UNRECOGNIZED_POLICY_STATE')
        if state['state']=='installed' and not con.execute("select has_function_privilege('ksu_runtime','ksu.site_passport_version()','EXECUTE')").fetchone()[0]:
            raise PolicyFailure('PG_SITE_SERVICE_PRIVILEGES',stage,reason='RUNTIME_CAPABILITY_EXECUTE_MISSING')
        return state


def _fingerprints(con,trace,stage):
    values={}
    for table in TABLES:
        with trace.step(stage+'.'+table):values.update(fingerprints(con,True,(table,)))
    return values


def readiness(dsn,role='admin',output=None,trace=None):
    """Bounded availability checks only; never scan/hash business-table contents."""
    trace=trace or Trace(output)
    con=_open(dsn,trace,role,True)
    try:
        _capabilities(con,trace,role);_state(con,trace,'state.before')
        for table in TABLES:
            with trace.step('readiness.tables.'+table):
                # No SELECT *, named cursor, count or TOAST value transfer here.
                con.execute(sql.SQL('select 1 from ksu.{} limit 1').format(sql.Identifier(table))).fetchone()
        with trace.step('readiness.locks'):
            trace.report['advisory_lock_holders']=con.execute("select count(*) from pg_locks where locktype='advisory' and database=(select oid from pg_database where datname=current_database()) and classid=0 and objid=170009 and granted").fetchone()[0]
        # An acknowledged ROLLBACK ends the read-only transaction before closing
        # the ingress socket. Do not rely solely on frontend EOF propagation.
        with trace.step('readiness.rollback'):con.rollback()
        trace.report.update(status='ready',readiness_verified=True,business_tables_verified=0,
            tables_accessible=len(TABLES),fingerprints_computed=False,rollback_confirmed=True)
        trace.save()
        return trace.report
    except BaseException:
        try:con.rollback();trace.report['rollback_confirmed']=True
        except Exception:trace.report['rollback_confirmed']=False
        try:trace.save()
        except Exception:pass
        raise
    finally:con.close()

def change_policies(dsn,rollback=False,proof=None,trace=None):
    trace=trace or Trace()
    con=_open(dsn,trace,'admin',False)
    desired='legacy' if rollback else 'installed'
    try:
        _capabilities(con,trace,'admin')
        with trace.step('locks.advisory'):
            if not con.execute('select pg_try_advisory_xact_lock(170009)').fetchone()[0]:
                raise PolicyFailure('PG_SITE_LOCK_BUSY','locks.advisory',reason='APPLICATION_WRITE_LOCK_BUSY')
        before_state=_state(con,trace,'state.before')
        if before_state['state']!=desired:
            with trace.step('locks.tables'):
                # Acquire all required locks before business reads; bounded lock_timeout
                # allows short readers to finish without a lock-upgrade deadlock.
                names=TABLES+('sessions','attempts')
                con.execute(sql.SQL('LOCK TABLE {} IN ACCESS EXCLUSIVE MODE').format(
                    sql.SQL(',').join(sql.Identifier('ksu',name) for name in names)))
        if before_state['state']==desired:
            # Known catalog, no DDL or business-row write: do not re-read the DB
            # after an already committed operation / lost COMMIT acknowledgement.
            trace.report.update(status='already_applied',already_applied=True,policy_version=0 if rollback else 1,
                business_data_unchanged=True,business_tables_verified=0,policy_changed=False,deployment_performed=False)
            with trace.step('transaction.rollback'):con.rollback()
            trace.report['rollback_confirmed']=True
            trace.save();return trace.report
        before=_fingerprints(con,trace,'fingerprints.before')
        trace.report['tables']=before
        with trace.step('backup.current'):
            if proof is not None and proof['tables']!=before:
                raise PolicyFailure('PG_SITE_POLICY_BACKUP_NOT_CURRENT','backup.current',reason='VERIFIED_BACKUP_NOT_CURRENT')
        with trace.step('ddl.policy'):
            path='006_site_passports_rollback.sql' if rollback else '006_site_passports.sql'
            con.execute((ROOT/'server/postgres'/path).read_text())
        if not rollback:
            with trace.step('ddl.viewer_projection'):
                from .viewer_schema import read_functions
                con.execute(read_functions())
        with trace.step('grants.runtime'):grant_runtime(con,'ksu_runtime')
        with trace.step('grants.backup'):grant_backup(con,'ksu_backup')
        state=_state(con,trace,'state.in_transaction')
        if state['state']!=desired:raise PolicyFailure('PG_SITE_STATE_UNEXPECTED','state.in_transaction',reason='EXPECTED_POLICY_STATE_NOT_REACHED')
        after=_fingerprints(con,trace,'fingerprints.after')
        with trace.step('integrity.compare'):
            if before!=after:raise PolicyFailure('PG_SITE_DATA_CHANGED','integrity.compare',reason='BUSINESS_FINGERPRINTS_DIFFER')
        with trace.step('transaction.commit'):con.commit()
        trace.report['transaction_committed']=True
        trace.report.update(status='committed',policy_version=0 if rollback else 1,
            business_data_unchanged=True,business_tables_verified=len(before),deployment_performed=False)
        trace.save()
    except BaseException:
        trace.report.update(policy_state='unknown',requires_state_check=True)
        try:
            con.rollback();trace.report['rollback_confirmed']=True
        except Exception:trace.report['rollback_confirmed']=False
        try:trace.save()
        except Exception:pass
        raise
    finally:con.close()
    # A new, independent connection confirms committed state. If it fails, a
    # subsequent command inspects actual state before deciding whether DDL is needed.
    with trace.step('state.confirm'):
        confirmed=readiness(dsn,'admin')
        if confirmed['policy_state']!=desired:raise PolicyFailure('PG_SITE_COMMIT_UNCONFIRMED','state.confirm',reason='COMMITTED_STATE_NOT_CONFIRMED')
    trace.report.update(status='verified',policy_state=desired,policy_state_scope='confirmed_new_connection',commit_confirmed=True);trace.save()
    return trace.report
