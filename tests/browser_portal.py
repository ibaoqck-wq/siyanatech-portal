"""Make the bilingual maintenance workflow through real browsers on loopback."""

import argparse
from contextlib import contextmanager
from pathlib import Path
import secrets
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright
from werkzeug.serving import WSGIRequestHandler, make_server

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from siyana import create_app
from siyana.auth import create_user
from test_portal import DEVICE, OTHER_REGION, OTHER_SCHOOL, PASSWORD, REGION, SCHOOL


class QuietHandler(WSGIRequestHandler):
    def log_request(self, *args):
        pass


@contextmanager
def serve():
    with TemporaryDirectory() as directory:
        app = create_app({'TESTING': True, 'INIT_DB': True,
                          'DATABASE': str(Path(directory) / 'browser.sqlite3'),
                          'SECRET_KEY': secrets.token_hex(32), 'REQUIRE_ADMIN_MFA': False})
        with app.app_context():
            create_user('browser_admin', PASSWORD, 'Fixture Administrator')
        client = app.test_client()
        headers = {'Origin': 'http://localhost'}
        response = client.post('/api/auth/login', headers=headers,
                               json={'username': 'browser_admin', 'password': PASSWORD})
        assert response.status_code == 200, response.status
        headers['X-CSRF-Token'] = client.get('/api/auth/session').json['csrfToken']
        for region, school in ((REGION, SCHOOL), (OTHER_REGION, OTHER_SCHOOL)):
            assert client.post('/api/regions', headers=headers, json={'name': region}).status_code in (200, 201)
            response = client.post(f'/api/regions/{region}/schools', headers=headers, json={'name': school})
            assert response.status_code in (200, 201), response.json
        with app.app_context():
            create_user('browser_tech', PASSWORD, 'Fixture Technician', role='tech', region=REGION)
        server = make_server('127.0.0.1', 0, app, threaded=True, request_handler=QuietHandler)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f'http://127.0.0.1:{server.server_port}'
        finally:
            server.shutdown()
            thread.join()
            server.server_close()


def login(page, site, username):
    response = page.goto(site, wait_until='load')
    assert response and response.ok
    page.locator('#login-user').fill(username)
    page.locator('#login-pass').fill(PASSWORD)
    page.locator('#login-submit').click()
    expect(page.locator('#app-wrapper')).to_be_visible()
    expect(page.locator('#login-screen')).to_be_hidden()
    assert page.evaluate('''() => Object.keys(localStorage).concat(Object.keys(sessionStorage))
                            .every(key => !/user|session|password|ticket|audit/i.test(key))''')


def check_accessibility(page, state):
    result = page.evaluate('''async () => (await axe.run({runOnly: {type: 'tag', values: [
        'wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'
    ]}})).violations.map(item => ({id: item.id, targets: item.nodes.map(node => node.target)}))''')
    assert not result, (state, result)


def check_admin(browser, site, viewport, *, axe):
    with browser.new_context(viewport=viewport, service_workers='block', reduced_motion='reduce') as context:
        outside = []
        errors = []
        context.route('**/*', lambda route: block_outside(route, site, outside))
        if axe:
            context.add_init_script(path=axe)
        page = context.new_page()
        page.on('pageerror', lambda error: errors.append(str(error)))
        login(page, site, 'browser_admin')
        expect(page.locator('html')).to_have_attribute('dir', 'rtl')
        expect(page.locator('html')).to_have_attribute('lang', 'ar')
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth + 2')
        if axe:
            check_accessibility(page, 'dashboard Arabic')

        page.locator('#app-wrapper [data-action="toggleLanguage"]').click()
        expect(page.locator('html')).to_have_attribute('dir', 'ltr')
        expect(page.locator('html')).to_have_attribute('lang', 'en')
        expect(page.locator('#dashboard-heading')).to_have_text('Dashboard')
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth + 2')
        if axe:
            check_accessibility(page, 'dashboard English')

        page.locator('#btn-admin').click()
        form = page.locator('#ticketForm')
        form.locator('#orderNumberInput').fill('BROWSER-EAST-1')
        form.locator('#selectRegion').select_option(REGION)
        form.locator('#selectSchool').select_option(SCHOOL)
        form.locator('#deviceType').select_option(DEVICE)
        form.locator('#supervisorName').fill('Fixture Coordinator')
        form.locator('button[type="submit"]').click()
        expect(page.locator('#tab-dashboard')).to_be_visible()
        expect(page.get_by_text('BROWSER-EAST-1', exact=True)).to_be_visible()
        search = page.locator('#ticket-search')
        search.fill('irrelevant fixture')
        expect(page.get_by_text('BROWSER-EAST-1', exact=True)).to_be_hidden()
        search.fill('BROWSER-EAST')
        expect(page.get_by_text('BROWSER-EAST-1', exact=True)).to_be_visible()

        context.set_offline(True)
        expect(page.locator('#network-status')).to_be_visible()
        context.set_offline(False)
        expect(page.locator('#network-status')).to_be_hidden()
        page.locator('[data-action="logout"]').click()
        expect(page.locator('#login-screen')).to_be_visible()
        expect(page.locator('#app-wrapper')).to_be_hidden()
        expect(page.locator('#login-pass')).to_have_value('')
        assert not errors and not outside, (errors, outside)


def block_outside(route, site, outside):
    parsed = urlsplit(route.request.url)
    if parsed.scheme == 'http' and parsed.netloc == urlsplit(site).netloc:
        route.continue_()
    else:
        outside.append(parsed.hostname or parsed.scheme)
        route.abort()


def check_technician(browser, site):
    with browser.new_context(viewport={'width': 390, 'height': 844}, service_workers='block') as context:
        outside = []
        context.route('**/*', lambda route: block_outside(route, site, outside))
        page = context.new_page()
        login(page, site, 'browser_tech')
        expect(page.locator('#tab-tech')).to_be_visible()
        expect(page.locator('#btn-users')).to_have_count(0)
        expect(page.locator('#btn-dashboard')).to_have_count(0)
        expect(page.locator('#techRegionFilter').get_by_role('option', name=OTHER_REGION, exact=True)).to_have_count(0)
        expect(page.get_by_text('BROWSER-EAST-1', exact=True)).to_be_visible()
        assert not outside, outside


def check_public_offline_shell(browser, site):
    with browser.new_context(viewport={'width': 390, 'height': 844}) as context:
        page = context.new_page()
        login(page, site, 'browser_tech')
        controlled = page.evaluate('''() => new Promise(resolve => {
            const workers = navigator.serviceWorker;
            if (workers?.controller) return resolve(true);
            const timer = setTimeout(() => resolve(false), 15000);
            workers?.addEventListener('controllerchange', () => {
                clearTimeout(timer);
                resolve(Boolean(workers.controller));
            }, {once: true});
        })''')
        assert controlled, 'Service worker did not control the portal'
        public_paths = page.evaluate('''async () => {
            const items = await Promise.all((await caches.keys()).map(async key => (await caches.open(key)).keys()));
            return items.flat().map(request => new URL(request.url).pathname).sort();
        }''')
        assert public_paths == ['/offline.html', '/portal.css'], public_paths

        context.set_offline(True)
        assert page.reload(wait_until='load').ok
        expect(page.get_by_role('heading', level=1)).to_have_text('تعذّر الاتصال ببوابة صيانة تك')
        expect(page.locator('form, #app-wrapper')).to_have_count(0)
        assert page.evaluate('''async () => {
            try { await fetch('/api/auth/session'); return false; }
            catch (_) { return true; }
        }'''), 'An offline request unexpectedly obtained a session response'

        context.set_offline(False)
        page.get_by_role('link', name='حاول الاتصال مجددًا').click()
        expect(page.locator('#app-wrapper')).to_be_visible()


def check_offline_logout(browser, site):
    with browser.new_context(viewport={'width': 390, 'height': 844}, service_workers='block') as context:
        page = context.new_page()
        logout_path = site + '/api/auth/logout'
        session_path = site + '/api/auth/session'
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))

        def expect_local_lock():
            expect(page.locator('#app-wrapper')).to_be_hidden()
            expect(page.locator('#login-screen')).to_be_visible()
            expect(page.locator('#logout-status')).to_be_visible()
            expect(page.locator('#login-submit')).to_be_disabled()
            expect(page.locator('#login-pass')).to_have_value('')
            expect(page.locator('#user-role-badge')).not_to_contain_text('Fixture Administrator')
            expect(page.locator('#toast-container')).to_be_empty()
            assert page.evaluate('Object.entries(sessionStorage)') == [['siyana:logout-pending', '1']]

        def expect_server_logout():
            expect(page.locator('#logout-status')).to_be_hidden()
            expect(page.locator('#logout-retry')).to_be_hidden()
            expect(page.locator('#login-submit')).to_be_enabled()
            expect(page.locator('#login-user')).to_be_focused()
            assert context.request.get(session_path).json() == {'user': None}
            assert page.evaluate('Object.entries(sessionStorage)') == []

        login(page, site, 'browser_admin')
        context.set_offline(True)
        page.locator('[data-action="logout"]').click()
        expect_local_lock()
        expect(page.locator('#logout-retry')).to_be_disabled()
        # APIRequestContext shares cookies, and is unaffected by renderer offline mode.
        assert context.request.get(session_path).json()['user']['username'] == 'browser_admin'
        with page.expect_response(logout_path) as automatic_retry:
            context.set_offline(False)
        assert automatic_retry.value.status == 200
        expect_server_logout()

        login(page, site, 'browser_admin')
        page.route(logout_path, lambda route: route.fulfill(status=503, json={'error': 'service_unavailable'}))
        with page.expect_response(logout_path):
            page.locator('[data-action="logout"]').click()
        expect_local_lock()
        expect(page.locator('#logout-retry')).to_be_enabled()

        requested = []
        page.on('request', lambda request: requested.append(request.url))
        page.reload(wait_until='networkidle')
        expect_local_lock()
        assert session_path not in requested, 'Pending logout must not rehydrate the workspace on reload'
        page.unroute(logout_path)
        with page.expect_response(logout_path) as explicit_retry:
            page.locator('#logout-retry').click()
        assert explicit_retry.value.status == 200
        expect_server_logout()
        assert not errors, errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--engine', choices=('chromium', 'webkit', 'firefox'), default='chromium')
    parser.add_argument('--executable')
    parser.add_argument('--axe', help='Optional local pinned axe.min.js')
    args = parser.parse_args()
    with sync_playwright() as play, getattr(play, args.engine).launch(executable_path=args.executable) as browser:
        for viewport in ({'width': 1366, 'height': 900}, {'width': 768, 'height': 900},
                         {'width': 390, 'height': 844}):
            with serve() as site:
                check_admin(browser, site, viewport, axe=args.axe)
                check_technician(browser, site)
            print(f'{args.engine} {browser.version} {viewport["width"]}px portal passed', flush=True)
        if args.engine == 'chromium':
            with serve() as site:
                check_public_offline_shell(browser, site)
            print('chromium: public-only cache, offline reload, private session denial, reconnect passed', flush=True)
            with serve() as site:
                check_offline_logout(browser, site)
            print('chromium: offline sign-out, session revocation and safe retry passed', flush=True)


if __name__ == '__main__':
    main()
