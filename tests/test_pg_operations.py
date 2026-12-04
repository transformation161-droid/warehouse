"""Safe diagnostics are tested with hostile messages, never production inputs."""
import json
from pathlib import Path
import tempfile
import unittest

from server.pg_operations import PolicyFailure,Trace


class Diagnostics(unittest.TestCase):
    def test_sqlstate_classification_and_exception_text_not_disclosed(self):
        for state,reason in [('55P03','LOCK_NOT_AVAILABLE'),('40P01','DEADLOCK'),('57014','STATEMENT_CANCELLED'),
                             ('25P04','TRANSACTION_TIMEOUT'),('42501','INSUFFICIENT_PRIVILEGE')]:
            class Untrusted(Exception):sqlstate=state
            error=Untrusted("password=SECRET DSN corporate row")
            safe=PolicyFailure('PG_SITE_OPERATION_REFUSED','ddl',error)
            self.assertEqual(safe.diagnostic['sqlstate'],state)
            self.assertEqual(safe.diagnostic['reason'],reason)
            self.assertNotIn('SECRET',str(safe));self.assertNotIn('corporate',str(safe))
    def test_no_sqlstate_is_not_invented_network_root_cause(self):
        from psycopg import OperationalError
        safe=PolicyFailure('PG_SITE_OPERATION_REFUSED','fingerprints.before.records',OperationalError('SECRET'))
        self.assertIsNone(safe.diagnostic['sqlstate'])
        self.assertEqual(safe.diagnostic['reason'],'CONNECTION_OR_CLIENT_INTERRUPTED_UNCLASSIFIED')
    def test_failure_report_preserves_stage_without_raw_exception(self):
        with tempfile.TemporaryDirectory() as folder:
            out=Path(folder)/'report.json';trace=Trace(str(out))
            with self.assertRaises(PolicyFailure):
                with trace.step('fingerprints.before.media'):
                    raise ValueError('PRIVATE DSN password')
            data=json.loads(out.read_text());self.assertEqual(data['stage'],'fingerprints.before.media')
            self.assertEqual(data['status'],'refused');self.assertFalse(data['transaction_committed'])
            self.assertNotIn('PRIVATE',out.read_text())

    def test_libpq_startup_without_sqlstate_has_safe_classification(self):
        from psycopg import OperationalError
        for message,reason in [('password authentication failed','AUTHENTICATION_REFUSED'),
                               ('too many connections for role','CONNECTION_LIMIT'),
                               ('SSL certificate verify failed','TLS_CERTIFICATE_REFUSED')]:
            safe=PolicyFailure('PG_SITE_OPERATION_REFUSED','connect.admin',OperationalError(message+' DSN password=SECRET corporate data'))
            self.assertEqual(safe.diagnostic['reason'],reason)
            self.assertIsNone(safe.diagnostic['sqlstate'])
            self.assertNotIn('SECRET',str(safe));self.assertNotIn('corporate',str(safe))
