"""Safe admin-operation diagnostics: never emit exception text, SQL, DSN or row data."""
from contextlib import contextmanager
from pathlib import Path
import re
import time
from .pg_backup import BackupError
from .backup_job import atomic_json

REASONS={'55P03':'LOCK_NOT_AVAILABLE','40P01':'DEADLOCK','57014':'STATEMENT_CANCELLED',
 '25P03':'IDLE_TRANSACTION_TIMEOUT','25P04':'TRANSACTION_TIMEOUT','53300':'CONNECTION_LIMIT',
 '53200':'SERVER_MEMORY_LIMIT','53100':'SERVER_DISK_LIMIT','42501':'INSUFFICIENT_PRIVILEGE',
 '25006':'READ_ONLY_TARGET','42P01':'REQUIRED_OBJECT_MISSING','3F000':'REQUIRED_SCHEMA_MISSING',
 '57P01':'SERVER_SHUTDOWN','57P02':'SERVER_CRASH_SHUTDOWN','57P03':'SERVER_NOT_READY',
 '28P01':'AUTHENTICATION_REFUSED','28000':'AUTHENTICATION_REFUSED',
 '08000':'CONNECTION_EXCEPTION','08001':'CONNECTION_NOT_ESTABLISHED','08003':'CONNECTION_DOES_NOT_EXIST',
 '08004':'CONNECTION_REJECTED','08006':'CONNECTION_FAILURE','08P01':'PROTOCOL_VIOLATION'}

# libpq sometimes exposes no SQLSTATE for connection startup/FATAL errors.
# Match only fixed observable phrases; never retain or print the exception text.
def client_reason(error,stage):
    message=str(error).lower()
    for phrase,reason in (
        ('password authentication failed','AUTHENTICATION_REFUSED'),
        ('too many connections','CONNECTION_LIMIT'),
        ('remaining connection slots','CONNECTION_LIMIT'),
        ('certificate verify failed','TLS_CERTIFICATE_REFUSED'),
        ('server does not support ssl','TLS_NOT_SUPPORTED'),
        ('could not translate host name','NAME_RESOLUTION_REFUSED')):
        if phrase in message:return reason
    return 'CONNECTION_NOT_ESTABLISHED_UNCLASSIFIED' if stage.startswith('connect') else 'CONNECTION_OR_CLIENT_INTERRUPTED_UNCLASSIFIED'



class PolicyFailure(BackupError):
    def __init__(self,code,stage,error=None,reason=None):
        state=getattr(error,'sqlstate',None)
        state=state if isinstance(state,str) and re.fullmatch('[A-Z0-9]{5}',state) else None
        kind=type(error).__name__ if error is not None else 'PolicyCheck'
        kind=kind if re.fullmatch('[A-Za-z0-9_]{1,80}',kind) else 'Exception'
        if reason is None:
            reason=REASONS.get(state)
        if reason is None:
            if kind=='OperationalError' and state is None:
                reason=client_reason(error,stage)
            else:reason='DATABASE_OPERATION_REFUSED' if state else 'LOCAL_OR_POLICY_CHECK_REFUSED'

        self.diagnostic={'stage':stage,'error_type':kind,'sqlstate':state,'reason':reason}
        super().__init__('stage='+stage+'; type='+kind+'; sqlstate='+(state or 'none')+'; reason='+reason,code)


class Trace:
    def __init__(self,output=None):
        self.output=Path(output) if output is not None else None
        self.report={'format':'ksu-site-operation-v2','status':'running','stage':'start','completed':[],
                     'transaction_committed':False,'production_deployment_performed':False}
    def save(self):
        if self.output:atomic_json(self.output,self.report)
    @contextmanager
    def step(self,name):
        self.report['stage']=name;self.save();start=time.monotonic()
        try:yield
        except PolicyFailure as error:
            if name=='transaction.commit':
                self.report.update(transaction_committed=None,requires_state_check=True)
            self.report.update(status='refused',diagnostic=error.diagnostic,code=error.code);self.save();raise
        except BackupError as error:
            self.report.update(status='refused',diagnostic={'stage':name,'error_type':type(error).__name__,'sqlstate':None,'reason':'BACKUP_GATE_REFUSED'},code=error.code);self.save();raise
        except Exception as error:
            if name=='transaction.commit':
                self.report.update(transaction_committed=None,requires_state_check=True)
            safe=PolicyFailure('PG_SITE_OPERATION_REFUSED',name,error)
            self.report.update(status='refused',diagnostic=safe.diagnostic,code=safe.code);self.save()
            raise safe from None
        else:
            self.report['completed'].append({'stage':name,'seconds':round(time.monotonic()-start,3)});self.save()
