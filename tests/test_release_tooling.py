"""Safe temp/native diagnostics; synthetic child processes and connection metadata only."""
import contextlib
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from server import managed_pg,pg_backup
from server.pg_backup import BackupError,run_tool


class Diagnostics(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='ksu-synthetic-pg-temp-')
        self.root=Path(self.temp.name)
        cert=self.root/'ca.pem';cert.write_text('DEMO test only')
        self.dsn=f'host=localhost port=5432 dbname=synthetic user=ksu_backup password=SECRET_SENTINEL sslmode=verify-full sslrootcert={cert}'
    def tearDown(self):self.temp.cleanup()
    def test_bad_explicit_tmpdir_has_safe_actionable_code(self):
        with patch.dict(os.environ,{'TMPDIR':str(self.root/'SECRET_PATH'/'missing')}):
            with self.assertRaises(BackupError) as found:run_tool('pg_restore',[],self.dsn)
        self.assertEqual(found.exception.code,'PG_TEMP_UNAVAILABLE')
        self.assertIn('errno=2',str(found.exception))
        self.assertIn('TMPDIR',str(found.exception))
        self.assertNotIn('SECRET',str(found.exception))
    def test_native_missing_executable_is_distinguished_from_temp_error(self):
        with patch.dict(os.environ,{'TMPDIR':str(self.root),'KSU_PG_RESTORE_BIN':str(self.root/'SECRET_NOT_EXECUTABLE')}):
            with self.assertRaises(BackupError) as found:run_tool('pg_restore',[],self.dsn)
        self.assertEqual(found.exception.code,'PG_TOOL_UNAVAILABLE')
        self.assertNotIn('SECRET',str(found.exception))
    def test_real_native_stderr_is_classified_never_printed(self):
        child=self.root/'native.py';child.write_text("import sys\nprint('password authentication failed SECRET_SENTINEL '+sys.argv[1],file=sys.stderr)\nsys.exit(2)\n")
        with patch.dict(os.environ,{'TMPDIR':str(self.root),'KSU_PG_RESTORE_BIN':sys.executable}):
            with self.assertRaises(BackupError) as found:run_tool('pg_restore',[str(child),'SECRET_ARG_DSN'],self.dsn)
        self.assertEqual(found.exception.code,'PG_TOOL_AUTH')
        self.assertIn('exit=2',str(found.exception))
        self.assertNotIn('SECRET',str(found.exception))
    def test_real_native_success_uses_private_tmp_and_removes_log(self):
        child=self.root/'native.py';child.write_text("print('SECRET_SENTINEL should remain private')\n")
        before=set(self.root.iterdir())
        with patch.dict(os.environ,{'TMPDIR':str(self.root),'KSU_PG_RESTORE_BIN':sys.executable}):
            run_tool('pg_restore',[str(child)],self.dsn)
        self.assertEqual(set(self.root.iterdir()),before)
    def test_cli_surfaces_safe_backup_error_and_hides_untrusted_exception_arguments(self):
        with patch.object(sys,'argv',['managed_pg','backup','--output','synthetic']),patch.object(managed_pg,'binding',return_value=self.dsn),patch.object(managed_pg,'transport'),patch.object(managed_pg,'preflight'):
            with patch.object(managed_pg,'backup_database',side_effect=BackupError('Set TMPDIR to private storage.','PG_TEMP_UNAVAILABLE')):
                with self.assertRaises(SystemExit) as found:managed_pg.main()
            self.assertIn('PG_TEMP_UNAVAILABLE',str(found.exception))
            self.assertIn('TMPDIR',str(found.exception))
            with patch.object(managed_pg,'backup_database',side_effect=FileNotFoundError(2,'SECRET_DSN', 'SECRET_PATH')):
                with self.assertRaises(SystemExit) as found:managed_pg.main()
            self.assertIn('errno=2',str(found.exception))
            self.assertNotIn('SECRET',str(found.exception))


if __name__=='__main__':unittest.main()
