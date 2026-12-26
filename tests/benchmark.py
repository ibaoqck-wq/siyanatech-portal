"""Compare cold login-page loads on loopback in Chromium with fixed throttling."""

import argparse
import json
from statistics import median
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright


BASELINE_CDNS = {'cdn.tailwindcss.com', 'cdnjs.cloudflare.com',
                 'fonts.googleapis.com', 'fonts.gstatic.com'}
PROFILE = {'offline': False, 'latency': 150, 'downloadThroughput': 200_000,
           'uploadThroughput': 93_750, 'connectionType': 'cellular4g'}
METRICS = ('fcp_ms', 'lcp_ms', 'load_ms', 'transferred_bytes', 'requests', 'third_party_requests')


def measure(browser, url, *, allow_cdns):
    origin = urlsplit(url).netloc
    with browser.new_context(viewport={'width': 390, 'height': 844},
                             service_workers='block', ignore_https_errors=allow_cdns) as context:
        def route_request(route):
            target = urlsplit(route.request.url)
            if target.netloc == origin or (allow_cdns and target.scheme == 'https' and
                                           target.hostname in BASELINE_CDNS):
                route.continue_()
            else:
                route.abort()

        context.route('**/*', route_request)
        page = context.new_page()
        page.add_init_script('''
            globalThis.benchmarkLcp = null;
            new PerformanceObserver((list) => {
                benchmarkLcp = list.getEntries().at(-1)?.startTime ?? benchmarkLcp;
            }).observe({type: 'largest-contentful-paint', buffered: true});
        ''')
        network = context.new_cdp_session(page)
        network.send('Network.enable')
        network.send('Network.setCacheDisabled', {'cacheDisabled': True})
        network.send('Network.emulateNetworkConditions', PROFILE)
        network.send('Emulation.setCPUThrottlingRate', {'rate': 4})
        requests = {}
        transferred = []
        failed = []
        network.on('Network.requestWillBeSent', lambda event: requests.__setitem__(
            event['requestId'], urlsplit(event['request']['url']).hostname))
        network.on('Network.loadingFinished', lambda event: transferred.append(event['encodedDataLength']))
        network.on('Network.loadingFailed', lambda event: failed.append(
            {'host': requests.get(event['requestId']), 'error': event['errorText']}))
        response = page.goto(url, wait_until='load', timeout=45_000)
        assert response and response.ok, 'The login page is unavailable'
        expect(page.locator('#login-user')).to_be_visible()
        page.evaluate('''async () => {
            await document.fonts.ready;
            await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
        }''')
        result = page.evaluate('''() => ({
          fcp_ms: Math.round(performance.getEntriesByName('first-contentful-paint')[0]?.startTime ?? 0),
          lcp_ms: Math.round(benchmarkLcp ?? 0),
          load_ms: Math.round(performance.getEntriesByType('navigation')[0].loadEventEnd),
        })''')
        assert all(result.values()), result
        local = urlsplit(url).hostname
        result.update(transferred_bytes=sum(transferred), requests=len(requests), request_errors=failed,
                      third_party_requests=sum(host not in (None, local) for host in requests.values()))
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline', required=True)
    parser.add_argument('--candidate')
    parser.add_argument('--runs', type=int, default=5)
    parser.add_argument('--executable')
    args = parser.parse_args()
    sites = {'baseline': args.baseline}
    if args.candidate:
        sites['candidate'] = args.candidate
    for url in sites.values():
        if urlsplit(url).hostname not in {'127.0.0.1', 'localhost', '::1'}:
            parser.error('Benchmark only local copies')
    if args.runs < 1:
        parser.error('At least one run is required')
    results = {name: [] for name in sites}
    with sync_playwright() as play, play.chromium.launch(executable_path=args.executable) as browser:
        for index in range(args.runs):
            order = list(sites) if index % 2 == 0 else list(reversed(sites))
            for name in order:
                results[name].append(measure(browser, sites[name], allow_cdns=(name == 'baseline')))
        print(json.dumps({
            'browser': browser.version,
            'method': 'cold anonymous login, loopback servers, alternating order, no service worker; '
                      'baseline permits the four original asset CDN hosts and uses isolated TLS trust override',
            'viewport': [390, 844], 'network': PROFILE, 'cpu_slowdown': 4,
            'samples': results,
            'median': {name: {key: median(row[key] for row in records) for key in METRICS}
                       for name, records in results.items()},
        }, indent=2))


if __name__ == '__main__':
    main()
