"""HTTP integration tests with a private database and fictional fixtures."""

import base64
import csv
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import io
from pathlib import Path
import secrets
import sqlite3
import struct
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import zlib

import pyotp

from siyana import create_app
from siyana.auth import create_user, hash_token
from siyana.core import SESSION_IDLE, SESSION_MAX_AGE


BASE = 'http://localhost'
PASSWORD = 'Fixture-only! 2026 / welcome 42'
REGION = 'REVIEW EAST'
SCHOOL = 'Fictional School E-12'
OTHER_REGION = 'REVIEW WEST'
OTHER_SCHOOL = 'Fictional School W-83'
DEVICE = 'شبكة وإنترنت'


def example_image():
    def chunk(kind, value):
        return struct.pack('!I', len(value)) + kind + value + struct.pack('!I', zlib.crc32(kind + value))

    png = (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('!2I5B', 2, 1, 8, 2, 0, 0, 0))
           + chunk(b'IDAT', zlib.compress(b'\x00\x10\x44\x88\x77\x33\x00')) + chunk(b'IEND', b''))
    return 'data:image/png;base64,' + base64.b64encode(png).decode('ascii')


class PortalTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.database = Path(directory.name) / 'fixture.sqlite3'
        self.app = create_app({
            'TESTING': True, 'INIT_DB': True, 'DATABASE': str(self.database),
            'SECRET_KEY': secrets.token_hex(32), 'REQUIRE_ADMIN_MFA': False,
            'SESSION_COOKIE_SECURE': False,
        })
        self.client = self.app.test_client()
        self.account('qa_admin', 'admin')
        self.admin = self.connect('qa_admin')
        for region, school in ((REGION, SCHOOL), (OTHER_REGION, OTHER_SCHOOL)):
            self.expect_status(self.write(self.admin, 'POST', '/api/regions', {'name': region}), 201, 200)
            self.expect_status(self.write(self.admin, 'POST', f'/api/regions/{region}/schools', {'name': school}), 201, 200)

    def account(self, username, role, region='ALL'):
        with self.app.app_context():
            create_user(username, PASSWORD, 'Test ' + username, role=role, region=region)

    def expect_status(self, response, *statuses):
        error = response.get_json(silent=True) if response.is_json else response.status
        self.assertIn(response.status_code, statuses, error)
        return response

    def connect(self, username, *, code=None):
        client = self.app.test_client()
        identity = {'username': username, 'password': PASSWORD}
        if code is not None:
            identity['code'] = code
        self.expect_status(client.post('/api/auth/login', headers={'Origin': BASE}, json=identity), 200)
        return client

    def session(self, client):
        return self.expect_status(client.get('/api/auth/session'), 200).json

    def write(self, client, method, url, payload=None, *, origin=BASE, token=None):
        csrf = self.session(client).get('csrfToken') if token is None else token
        headers = {'Origin': origin}
        if csrf is not None:
            headers['X-CSRF-Token'] = csrf
        return client.open(url, method=method, json={} if payload is None else payload, headers=headers)

    def ticket(self, client, order_id, *, region=REGION, school=SCHOOL, **options):
        return self.write(client, 'POST', '/api/tickets', {
            'id': order_id, 'region': region, 'school': school, 'device': DEVICE,
            'supervisor': 'Test Field Reporter', 'sla': 'High', **options,
        })

    def tickets(self, client):
        return self.expect_status(client.get('/api/tickets'), 200).json['tickets']

    def action(self, client, ticket_id, action, version, **options):
        return self.write(client, 'POST', f'/api/tickets/{ticket_id}/action', {
            'action': action, 'version': version, **options,
        })

    def test_login_http_only_cookie_logout_and_no_credentials_in_responses(self):
        self.assertIsNone(self.session(self.client)['user'])
        self.expect_status(self.client.get('/api/tickets'), 401)
        rejected = self.client.post('/api/auth/login', headers={'Origin': BASE},
                                    json={'username': 'qa_admin', 'password': 'fixture wrong'})
        self.expect_status(rejected, 401, 403)
        self.assertNotIn('fixture wrong', rejected.get_data(as_text=True))
        success = self.expect_status(self.client.post('/api/auth/login', headers={'Origin': BASE},
                                     json={'username': 'qa_admin', 'password': PASSWORD}), 200)
        self.assertIn('HttpOnly', str(success.headers.getlist('Set-Cookie')))
        session = self.session(self.client)
        self.assertEqual(session['user']['role'], 'admin')
        self.assertNotIn(PASSWORD, str(session))
        users = self.expect_status(self.client.get('/api/users'), 200)
        self.assertNotIn(PASSWORD, users.get_data(as_text=True))
        self.assertNotIn('password', users.json['users'][0])
        self.assertIn('no-store', users.headers.get('Cache-Control', ''))
        self.expect_status(self.write(self.client, 'POST', '/api/auth/logout'), 200, 204)
        self.expect_status(self.client.get('/api/tickets'), 401)

    def test_cross_origin_and_missing_csrf_do_not_write(self):
        self.expect_status(self.client.post('/api/auth/login', headers={'Origin': 'https://unrelated.example'},
                                            json={'username': 'qa_admin', 'password': PASSWORD}), 403)
        self.expect_status(self.write(self.admin, 'POST', '/api/regions', {'name': 'EXTERNAL'},
                                      origin='https://unrelated.example'), 403)
        self.expect_status(self.write(self.admin, 'POST', '/api/regions', {'name': 'MISSING'}, token=''), 403)
        self.expect_status(self.write(self.admin, 'POST', '/api/regions', {'name': 'MISCOMPARE'}, token='invalid'), 403)
        self.assertEqual(set(self.admin.get('/api/regions').json['regions']), {REGION, OTHER_REGION})

    def test_server_enforces_idle_and_absolute_session_expiry(self):
        for column, maximum_age in (('last_seen', SESSION_IDLE), ('created_at', SESSION_MAX_AGE)):
            with self.subTest(column=column):
                client = self.connect('qa_admin')
                csrf = self.session(client)['csrfToken']
                token = hash_token(client.get_cookie('siyana_session').value)
                with closing(sqlite3.connect(self.database)) as db, db:
                    db.execute(f'UPDATE sessions SET {column}={column}-? WHERE token_hash=?',
                               (maximum_age + 1, token))
                self.expect_status(client.get('/api/regions'), 401)
                self.expect_status(self.write(client, 'POST', '/api/regions', {'name': 'EXPIRED'}, token=csrf), 401)
                self.assertIsNone(self.session(client)['user'])

    def test_seven_roles_area_and_privileged_api_separation(self):
        self.expect_status(self.ticket(self.admin, 'E-01'), 201, 200)
        self.expect_status(self.ticket(self.admin, 'W-01', region=OTHER_REGION, school=OTHER_SCHOOL), 201, 200)
        for role in ('ops_mgr', 'inspector', 'supervisor', 'coordinator', 'tech', 'auditor'):
            with self.subTest(role=role):
                username = 'qa_' + role
                self.account(username, role, REGION)
                client = self.connect(username)
                self.assertEqual(set(client.get('/api/regions').json['regions']), {REGION})
                self.assertEqual([ticket['id'] for ticket in self.tickets(client)], ['E-01'])
                self.expect_status(client.get('/api/users'), 403)
                self.expect_status(self.write(client, 'POST', '/api/regions', {'name': 'NO ACCESS'}), 403)
                result = client.get('/api/audit')
                if role in {'ops_mgr', 'auditor'}:
                    self.expect_status(result, 200)
                    self.assertNotIn('W-01', result.get_data(as_text=True))
                else:
                    self.expect_status(result, 403)
        self.assertEqual({ticket['id'] for ticket in self.tickets(self.admin)}, {'E-01', 'W-01'})

    def test_reject_closure_and_assigned_workflow(self):
        for role in ('coordinator', 'tech', 'supervisor', 'inspector'):
            self.account(f'qa_{role}', role, REGION)
        self.account('qa_tech_two', 'tech', REGION)
        coordinator, tech, supervisor, inspector, other = (
            self.connect(f'qa_{role}') for role in ('coordinator', 'tech', 'supervisor', 'inspector', 'tech_two'))
        self.expect_status(self.ticket(coordinator, 'SEC-1', image=example_image()), 201, 200)
        self.expect_status(self.action(inspector, 'SEC-1', 'inspector_close', 1), 409, 422)
        version = self.tickets(coordinator)[0]['version']
        self.expect_status(self.action(tech, 'SEC-1', 'assign_technician', version, username='qa_tech_two'), 403)
        self.expect_status(self.action(coordinator, 'SEC-1', 'assign_technician', version, username='qa_tech'), 200)
        self.assertEqual(self.tickets(other), [])
        self.expect_status(other.get('/api/tickets/SEC-1/image/report'), 404)
        current = self.tickets(tech)[0]['version']
        self.expect_status(self.action(tech, 'SEC-1', 'tech_submit', current, comment='Fixture completion',
                                       image=example_image()), 200)
        self.expect_status(self.action(tech, 'SEC-1', 'tech_progress', current, comment='Stale update'), 409)
        current = self.tickets(supervisor)[0]['version']
        self.expect_status(self.action(supervisor, 'SEC-1', 'supervisor_reject', current, reason='Check bearings'), 200)
        current = self.tickets(tech)[0]['version']
        self.expect_status(self.action(tech, 'SEC-1', 'tech_submit', current, comment='Check complete'), 200)
        current = self.tickets(supervisor)[0]['version']
        self.expect_status(self.action(supervisor, 'SEC-1', 'supervisor_approve', current), 200)
        current = self.tickets(inspector)[0]['version']
        self.expect_status(self.action(inspector, 'SEC-1', 'inspector_close', current), 200)
        self.assertEqual(self.tickets(inspector)[0]['status'], 'مغلق ومعتمد نهائياً')
        audit = self.expect_status(self.admin.get('/api/audit'), 200).json['logs']
        self.assertGreaterEqual(sum(row['orderId'] == 'SEC-1' for row in audit), 6)

    def test_image_requires_auth_region_and_a_supported_raster(self):
        self.expect_status(self.ticket(self.admin, 'IMG-1', image=example_image()), 201, 200)
        self.expect_status(self.ticket(self.admin, 'IMG-2', image='data:text/plain;base64,SGVsbG8='), 400, 422)
        self.account('qa_img_east', 'tech', REGION)
        self.account('qa_img_west', 'tech', OTHER_REGION)
        image_path = '/api/tickets/IMG-1/image/report'
        image = self.expect_status(self.connect('qa_img_east').get(image_path), 200)
        self.assertIn(image.mimetype, {'image/png', 'image/webp', 'image/jpeg'})
        self.assertIn('no-store', image.headers.get('Cache-Control', ''))
        self.assertEqual(image.headers.get('X-Content-Type-Options'), 'nosniff')
        self.expect_status(self.client.get(image_path), 401)
        self.expect_status(self.connect('qa_img_west').get(image_path), 404)
        self.assertEqual(len(self.tickets(self.admin)), 1)

    def test_duplicate_warning_acknowledgment_and_idempotent_retry(self):
        first = self.expect_status(self.ticket(self.admin, 'DUP-1', requestId='same-operation'), 201, 200)
        second = self.expect_status(self.ticket(self.admin, 'DUP-1', requestId='same-operation'), 201, 200)
        self.assertEqual(first.json['ticket']['id'], second.json['ticket']['id'])
        self.expect_status(self.ticket(self.admin, 'DUP-2', requestId='same-operation'), 409)
        warning = self.expect_status(self.ticket(self.admin, 'DUP-2'), 409)
        self.assertIn('duplicate', warning.get_data(as_text=True))
        self.expect_status(self.ticket(self.admin, 'DUP-2', allowDuplicate=True), 201, 200)
        self.expect_status(self.ticket(self.admin, 'DUP-2', allowDuplicate=True), 409)
        self.assertEqual({ticket['id'] for ticket in self.tickets(self.admin)}, {'DUP-1', 'DUP-2'})

    def test_two_sessions_cannot_overwrite_one_ticket(self):
        self.account('qa_worker', 'tech', REGION)
        self.expect_status(self.ticket(self.admin, 'CON-1'), 201, 200)
        version = self.tickets(self.admin)[0]['version']
        sessions = [self.connect('qa_worker') for _ in range(2)]

        def update(client):
            return self.action(client, 'CON-1', 'tech_progress', version, comment='Concurrent fixture').status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(update, sessions)), [200, 409])
        self.assertEqual(self.tickets(self.admin)[0]['version'], version + 1)

    def test_school_and_region_rename_and_archive_preserve_history(self):
        self.account('qa_scope', 'supervisor', REGION)
        client = self.connect('qa_scope')
        self.expect_status(self.ticket(client, 'ST-1'), 201, 200)
        self.expect_status(self.write(self.admin, 'PATCH', f'/api/regions/{REGION}/schools/{SCHOOL}',
                                      {'name': 'Fictional School Renamed'}), 200, 204)
        self.expect_status(self.write(self.admin, 'PATCH', f'/api/regions/{REGION}',
                                      {'name': 'REVIEW NORTHEAST'}), 200, 204)
        saved = self.tickets(client)[0]
        self.assertEqual((saved['region'], saved['school']), ('REVIEW NORTHEAST', 'Fictional School Renamed'))
        self.expect_status(self.write(self.admin, 'DELETE', '/api/regions/REVIEW NORTHEAST/schools/Fictional School Renamed'), 200, 204)
        self.assertEqual(self.tickets(client)[0]['school'], 'Fictional School Renamed')
        self.assertEqual(self.admin.get('/api/regions').json['regions']['REVIEW NORTHEAST'], [])
        self.expect_status(self.write(self.admin, 'DELETE', '/api/regions/REVIEW NORTHEAST'), 200, 204)
        self.expect_status(client.get('/api/tickets'), 401)
        self.assertEqual(self.tickets(self.admin)[0]['id'], 'ST-1')
        self.assertNotIn('REVIEW NORTHEAST', self.admin.get('/api/regions').json['regions'])

    def test_mfa_blocks_admin_work_and_prevents_reusing_a_confirmed_code(self):
        self.app.config['REQUIRE_ADMIN_MFA'] = True
        with patch('siyana.auth.time') as clock:
            clock.time.return_value = 1_800_000_000
            client = self.connect('qa_admin')
            self.assertTrue(self.session(client)['mfaRequired'])
            self.expect_status(client.get('/api/tickets'), 403)
            self.expect_status(self.write(client, 'POST', '/api/auth/mfa/confirm', {'code': '123456'}), 403)
            enrollment = self.expect_status(self.write(client, 'POST', '/api/auth/mfa/setup'), 200).json
            self.assertTrue(enrollment['qr'].startswith('data:image/png;base64,'))
            otp = pyotp.TOTP(enrollment['secret'])
            code = otp.at(clock.time.return_value)
            self.expect_status(self.write(client, 'POST', '/api/auth/mfa/confirm', {'code': code}), 200)
            self.assertTrue(self.session(client)['mfaEnabled'])
            self.assertFalse(self.session(client)['mfaRequired'])
            self.expect_status(client.get('/api/tickets'), 200)
            self.expect_status(self.write(client, 'POST', '/api/auth/logout'), 200)
            self.expect_status(self.client.post('/api/auth/login', headers={'Origin': BASE},
                               json={'username': 'qa_admin', 'password': PASSWORD}), 401)
            self.expect_status(self.client.post('/api/auth/login', headers={'Origin': BASE},
                               json={'username': 'qa_admin', 'password': PASSWORD, 'code': code}), 401)
            clock.time.return_value += 30
            self.connect('qa_admin', code=otp.at(clock.time.return_value))
        with closing(sqlite3.connect(self.database)) as db:
            encrypted = db.execute("SELECT mfa_key FROM users WHERE username='qa_admin'").fetchone()[0]
            self.assertNotIn(enrollment['secret'].encode(), encrypted)

    def test_security_headers_static_allowlist_and_append_only_audit(self):
        home = self.expect_status(self.client.get('/'), 200)
        self.addCleanup(home.close)
        self.assertIn("script-src 'self'", home.headers['Content-Security-Policy'])
        self.assertIn("object-src 'none'", home.headers['Content-Security-Policy'])
        self.assertNotIn('unsafe-eval', home.headers['Content-Security-Policy'])
        self.assertEqual(home.headers.get('X-Frame-Options'), 'DENY')
        self.expect_status(self.client.get('/app.js'), 404)
        self.expect_status(self.client.get('/requirements.txt'), 404)
        self.expect_status(self.client.get('/assets/ui/../README.md'), 404)
        with closing(sqlite3.connect(self.database)) as db:
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE audit_log SET details = 'rewritten'")
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute('DELETE FROM audit_log')

    def test_csv_uses_the_same_region_scope_as_the_api(self):
        self.account('qa_csv', 'auditor', REGION)
        self.expect_status(self.ticket(self.admin, 'E-CSV'), 201, 200)
        self.expect_status(self.ticket(self.admin, 'W-CSV', region=OTHER_REGION, school=OTHER_SCHOOL), 201, 200)
        response = self.expect_status(self.connect('qa_csv').get('/api/tickets.csv'), 200)
        rows = list(csv.reader(io.StringIO(response.get_data(as_text=True))))
        self.assertTrue(any('E-CSV' in row for row in rows))
        self.assertFalse(any('W-CSV' in row for row in rows))
        self.assertEqual(len(rows), 2)

    def test_admin_deactivation_revokes_live_session(self):
        client_data = {'username': 'qa_active', 'password': PASSWORD, 'name': 'Test Active',
                       'role': 'auditor', 'region': REGION}
        self.expect_status(self.write(self.admin, 'POST', '/api/users', client_data), 200, 201)
        active = self.connect('qa_active')
        self.expect_status(active.get('/api/tickets'), 200)
        self.expect_status(self.write(self.admin, 'DELETE', '/api/users/qa_active'), 200, 204)
        self.expect_status(active.get('/api/tickets'), 401, 403)
        self.assertIsNone(self.session(active)['user'])


if __name__ == '__main__':
    unittest.main()
