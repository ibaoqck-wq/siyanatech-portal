"""Exercise migration, integrity verification, and restoration as maintenance commands."""

from contextlib import closing
import json
from pathlib import Path
import secrets
import sqlite3
import stat
from tempfile import TemporaryDirectory
import unittest

from siyana import create_app
from siyana.auth import create_user
from test_portal import BASE, DEVICE, PASSWORD, REGION, SCHOOL, example_image


class MaintenanceTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)
        self.database = self.path / 'original.sqlite3'
        self.app = create_app({'TESTING': True, 'INIT_DB': True, 'DATABASE': str(self.database),
                               'SECRET_KEY': secrets.token_hex(32), 'REQUIRE_ADMIN_MFA': False})
        with self.app.app_context():
            create_user('fixture_owner', PASSWORD, 'Fixture Owner')
        self.runner = self.app.test_cli_runner()

    @staticmethod
    def valid_bundle():
        return {'version': 1, 'regions': {REGION: [SCHOOL]}, 'tickets': [
            {'id': 'IMPORTED-001', 'region': REGION, 'school': SCHOOL, 'device': DEVICE,
             'supervisor': 'Synthetic Reporter', 'sla': 'High', 'details': 'Fixture migrated from legacy',
             'image': example_image(), 'techComment': '', 'techImage': '', 'completedBy': '',
             'status': 'قيد المعالجة الميدانية', 'date': '2026-12-08 08:00'},
        ]}

    def import_file(self, bundle):
        source = self.path / 'legacy-fixture.json'
        source.write_text(json.dumps(bundle, ensure_ascii=False), encoding='utf8')
        return str(source)

    def rows(self, database, statement):
        with closing(sqlite3.connect(database)) as db:
            return db.execute(statement).fetchall()

    def test_validate_only_apply_and_repeated_import(self):
        source = self.import_file(self.valid_bundle())
        dry = self.runner.invoke(args=['migrate-legacy', source])
        self.assertEqual(dry.exit_code, 0, dry.output)
        self.assertIn('Validation only', dry.output)
        self.assertEqual(self.rows(self.database, 'SELECT name FROM regions'), [])
        self.assertEqual(self.rows(self.database, 'SELECT order_id FROM tickets'), [])
        command = ['migrate-legacy', source, '--apply', '--actor', 'fixture_owner']
        operation = self.runner.invoke(args=command)
        self.assertEqual(operation.exit_code, 0, operation.output)
        self.assertEqual(self.rows(self.database, 'SELECT order_id FROM tickets'), [('IMPORTED-001',)])
        self.assertEqual(self.rows(self.database, 'SELECT count(*) FROM ticket_images'), [(1,)])
        self.assertEqual(self.rows(self.database,
                         "SELECT count(*) FROM audit_log WHERE event_type='LEGACY_IMPORT'"), [(1,)])
        self.assertNotEqual(self.runner.invoke(args=command).exit_code, 0)
        self.assertEqual(self.rows(self.database, 'SELECT count(*) FROM tickets'), [(1,)])

    def test_malformed_second_record_and_credential_field_import_nothing(self):
        bundle = self.valid_bundle()
        invalid = dict(bundle['tickets'][0], id='INVALID-002', techImage='data:text/plain;base64,SGVsbG8=')
        bundle['tickets'].append(invalid)
        operation = ['migrate-legacy', self.import_file(bundle), '--apply', '--actor', 'fixture_owner']
        self.assertNotEqual(self.runner.invoke(args=operation).exit_code, 0)
        self.assertEqual(self.rows(self.database, 'SELECT name FROM regions'), [])
        self.assertEqual(self.rows(self.database, 'SELECT order_id FROM tickets'), [])
        bundle = self.valid_bundle()
        bundle['users'] = [{'username': 'fixture-local-only', 'pass': 'synthetic never migrate'}]
        self.assertNotEqual(self.runner.invoke(args=['migrate-legacy', self.import_file(bundle)]).exit_code, 0)
        self.assertEqual(self.rows(self.database, 'SELECT username FROM users'), [('fixture_owner',)])

    def test_backup_restore_has_data_and_invalidates_login_sessions(self):
        client = self.app.test_client()
        login = client.post('/api/auth/login', headers={'Origin': BASE},
                            json={'username': 'fixture_owner', 'password': PASSWORD})
        self.assertEqual(login.status_code, 200, login.json)
        self.assertEqual(self.rows(self.database, 'SELECT count(*) FROM sessions'), [(1,)])
        migrated = self.runner.invoke(args=[
            'migrate-legacy', self.import_file(self.valid_bundle()), '--apply', '--actor', 'fixture_owner',
        ])
        self.assertEqual(migrated.exit_code, 0, migrated.output)
        backup = self.path / 'backup.sqlite3'
        restored = self.path / 'restored.sqlite3'
        result = self.runner.invoke(args=['backup-db', str(backup)])
        self.assertEqual(result.exit_code, 0, result.output)
        result = self.runner.invoke(args=['restore-db', str(backup), str(restored)])
        self.assertEqual(result.exit_code, 0, result.output)
        for copy in (backup, restored):
            self.assertEqual(stat.S_IMODE(copy.stat().st_mode), 0o600)
            self.assertEqual(self.rows(copy, 'PRAGMA integrity_check'), [('ok',)])
            self.assertEqual(self.rows(copy, 'PRAGMA foreign_key_check'), [])
            self.assertEqual(self.rows(copy, 'SELECT order_id FROM tickets'), [('IMPORTED-001',)])
            self.assertEqual(self.rows(copy, 'SELECT count(*) FROM ticket_images'), [(1,)])
        self.assertEqual(self.rows(restored, 'SELECT count(*) FROM sessions'), [(0,)])
        self.assertEqual(self.rows(restored, 'SELECT count(*) FROM auth_attempts'), [(0,)])
        self.assertEqual(self.rows(restored, 'PRAGMA journal_mode'), [('wal',)])
        checksum = restored.read_bytes()
        repeated = self.runner.invoke(args=['restore-db', str(backup), str(restored)])
        self.assertNotEqual(repeated.exit_code, 0)
        self.assertEqual(restored.read_bytes(), checksum)

    def test_restore_refuses_a_copy_missing_database_protections(self):
        backup = self.path / 'incomplete.sqlite3'
        restored = self.path / 'must-not-exist.sqlite3'
        result = self.runner.invoke(args=['backup-db', str(backup)])
        self.assertEqual(result.exit_code, 0, result.output)
        with closing(sqlite3.connect(backup)) as db:
            db.execute('DROP TRIGGER audit_no_update')
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone(), ('ok',))
        result = self.runner.invoke(args=['restore-db', str(backup), str(restored)])
        self.assertNotEqual(result.exit_code, 0)
        self.assertIn('expected SiyanaTech schema and constraints', result.output)
        self.assertFalse(restored.exists())


if __name__ == '__main__':
    unittest.main()
