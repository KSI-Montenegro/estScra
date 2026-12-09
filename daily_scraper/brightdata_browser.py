"""Bright Data Browser API transport. Credentials remain in process memory."""
import base64
import json
import re
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen
from url_utils import transport_url


class BrowserFailure(Exception):
    pass


# Realitica's page for an expired or deleted ad (HR/EN/DE wording).
REALITICA_NOT_FOUND = re.compile(
    r'Oglas\s+Nije\s+Prona|oglas\s+vi\S+e\s+nije\s+va\S+e\S+i|Listing\s+Not\s+Found|Anzeige\s+nicht\s+gefunden', re.I)


# A kept session is replaced after this many pages or seconds, so a long run never leans on one old session.
SESSION_PAGES = 150
SESSION_SECONDS = 600
# Page answers that leave a kept session usable; any other failure closes it.
SESSION_SAFE_FAILURES = {'realitica_listing_not_found', 'browser_source_http_404', 'browser_source_http_410'}


class BrowserAPI:
    def __init__(self, key, zone, allowed_hosts, max_body=8_000_000, keep_session=False):
        """keep_session: reuse one remote browser for page fetches. Measured on Realitica (Dec 2026): a new session
        takes ~28 s to get past the site's check, every later page in the same session ~2-3 s. Images stay one
        session each (their challenge handling watches a fresh page's responses)."""
        self.key, self.zone = key, zone
        self.allowed_hosts, self.max_body = allowed_hosts, max_body
        self.credentials = None
        self.unavailable = False
        self.keep_session = keep_session
        self.session = None
        self.exit_hook = False

    def close(self):
        session, self.session = self.session, None
        if session:
            for step in (session['browser'].close, session['playwright'].stop):
                try:
                    step()
                except Exception:
                    pass

    def kept_get(self, url, headers):
        from playwright.sync_api import sync_playwright
        phase = 'connect'
        try:
            if self.session and (self.session['pages'] >= SESSION_PAGES or
                                 time.monotonic() - self.session['started'] >= SESSION_SECONDS):
                self.close()
            if self.session is None:
                playwright = sync_playwright().start()
                try:
                    browser = playwright.chromium.connect_over_cdp(
                        'wss://brd.superproxy.io:9222', headers=headers, timeout=20_000)
                except Exception:
                    playwright.stop()
                    raise
                self.session = {'playwright': playwright, 'browser': browser, 'page': None,
                                'started': time.monotonic(), 'pages': 0}
                if not self.exit_hook:
                    import atexit
                    atexit.register(self.close)
                    self.exit_hook = True
                phase = 'configure'
                page = browser.new_page()
                # Save photo/font transfer on the portals; challenge resources on other hosts are left alone.
                page.route('**/*', lambda route: route.abort()
                           if route.request.resource_type in ('image', 'media', 'font')
                           and urlsplit(route.request.url).hostname in self.allowed_hosts
                           else route.continue_())
                self.session['page'] = page
            page = self.session['page']
            self.session['pages'] += 1
            phase = 'navigate'
            response = page.goto(transport_url(url), wait_until='domcontentloaded', timeout=60_000)
            phase = 'content'
            return self.read_page(page, url, response)
        except BrowserFailure as exc:
            if str(exc) not in SESSION_SAFE_FAILURES:
                self.close()
            raise
        except Exception as exc:
            self.close()
            raise self.classify(exc, phase) from None

    def classify(self, exc, phase):
        # Playwright errors can contain auth headers and CDP endpoints. Only
        # fixed classifications leave this transport, never the raw error.
        message = str(exc)
        if 'ECONNREFUSED' in message:
            self.unavailable = True
            return BrowserFailure('browser_network_port_refused')
        if any(code in message for code in ('401 Unauthorized', '407', 'auth_failed')):
            self.unavailable = True
            return BrowserFailure('browser_authentication_failed')
        if 'ERR_ABORTED' in message:
            return BrowserFailure('browser_navigation_aborted')
        if 'Execution context was destroyed' in message:
            return BrowserFailure('browser_page_context_changed')
        if 'has been closed' in message or 'Connection closed' in message:
            return BrowserFailure('browser_session_closed')
        if type(exc).__name__ == 'TimeoutError':
            return BrowserFailure('browser_' + phase + '_timeout')
        return BrowserFailure('browser_' + phase + '_failed')

    def read_page(self, page, url, response):
        deadline = time.monotonic() + 30
        while re.search(r'just a moment|checking your browser', page.title(), re.I):
            if time.monotonic() >= deadline:
                raise BrowserFailure('browser_challenge_not_resolved')
            page.wait_for_timeout(1000)
        if (urlsplit(url).hostname in ('realitica.com', 'www.realitica.com') and
                (response is None or response.status not in (404, 410, 429))):
            selector = '#listing_body' if '/listing/' in urlsplit(url).path else 'a[href*="/listing/"]'
            # AWS-style 202 pages may have a blank/ordinary title.
            # Wait for source content, within the same challenge budget.
            # An expired/deleted ad resolves the challenge to a normal page
            # without #listing_body ("Oglas Nije Pronađen"): report it as
            # gone instead of as an unresolved challenge.
            slices = 0
            while not page.locator(selector).count():
                if selector == '#listing_body' and REALITICA_NOT_FOUND.search(str(page.content())):
                    raise BrowserFailure('realitica_listing_not_found')
                remaining = deadline - time.monotonic()
                if remaining <= 0 or slices >= 20:
                    raise BrowserFailure('browser_challenge_not_resolved')
                slices += 1
                try:
                    page.wait_for_selector(selector, state='attached',
                                           timeout=max(1, int(min(2, remaining) * 1000)))
                    break
                except Exception as exc:
                    if type(exc).__name__ != 'TimeoutError':
                        raise
        if response and response.status == 429:
            raise BrowserFailure('browser_source_http_429')
        # A provider challenge can reload the page; accept only an
        # actual listing/search DOM, validated by the caller as well.
        final = page.url
        if urlsplit(final).scheme != 'https' or urlsplit(final).hostname not in self.allowed_hosts:
            raise BrowserFailure('browser_redirect_host_invalid')
        body = page.content().encode()
        if len(body) > self.max_body:
            raise BrowserFailure('browser_response_too_large')
        if response and response.status >= 400:
            if response.status != 403 or not page.locator('h1, #listing_body, a[href*="/id-"]').count():
                raise BrowserFailure('browser_source_http_' + str(response.status))
        return body, final, 'brightdata_browser_api'

    def account_get(self, path, params=None):
        url = 'https://api.brightdata.com' + path
        if params:
            url += '?' + urlencode(params)
        req = Request(url, headers={'Authorization': 'Bearer ' + self.key})
        try:
            with urlopen(req, timeout=25) as response:
                return json.loads(response.read(1_000_000))
        except HTTPError as exc:
            raise BrowserFailure('browser_account_http_' + str(exc.code)) from None
        except (ValueError, URLError, OSError):
            raise BrowserFailure('browser_account_lookup_failed') from None

    def auth_headers(self):
        if self.credentials is None:
            account = self.account_get('/status')
            config = self.account_get('/zone', {'zone': self.zone})
            if not isinstance(account, dict) or not isinstance(config, dict):
                raise BrowserFailure('browser_account_response_invalid')
            if config.get('plan', {}).get('type') != 'browser_api':
                raise BrowserFailure('configured_zone_is_not_browser_api')
            customer, passwords = account.get('customer'), config.get('password')
            if not isinstance(customer, str) or not re.fullmatch(r'[A-Za-z0-9_-]+', customer):
                raise BrowserFailure('browser_customer_id_missing')
            if not re.fullmatch(r'[A-Za-z0-9_-]+', self.zone):
                raise BrowserFailure('browser_zone_invalid')
            if not isinstance(passwords, list) or not passwords or not isinstance(passwords[0], str):
                raise BrowserFailure('browser_zone_password_missing')
            username = 'brd-customer-' + customer + '-zone-' + self.zone
            self.credentials = base64.b64encode((username + ':' + passwords[0]).encode()).decode()
        return {'Authorization': 'Basic ' + self.credentials}

    def get(self, url, binary=False):
        if urlsplit(url).scheme != 'https' or urlsplit(url).hostname not in self.allowed_hosts:
            raise BrowserFailure('browser_unsupported_url')
        if self.unavailable:
            raise BrowserFailure('brightdata_browser_unavailable')
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            raise BrowserFailure('install_playwright_for_browser_api') from None
        headers = self.auth_headers()
        if self.keep_session and not binary:
            return self.kept_get(url, headers)
        phase = 'connect'
        try:
            with sync_playwright() as p:
                browser = p.chromium.connect_over_cdp(
                    'wss://brd.superproxy.io:9222', headers=headers, timeout=20_000)
                try:
                    phase = 'configure'
                    page = browser.new_page()
                    image_responses = []
                    def main_image(candidate):
                        try:
                            return (candidate.status == 200 and
                                    candidate.headers.get('content-type', '').lower().startswith('image/') and
                                    candidate.request.is_navigation_request() and candidate.frame == page.main_frame and
                                    urlsplit(candidate.url).scheme == 'https' and
                                    urlsplit(candidate.url).hostname in self.allowed_hosts)
                        except Exception:
                            return False
                    if binary:
                        page.on('response', lambda candidate: image_responses.append(candidate)
                                if main_image(candidate) else None)
                    # Save photo/font transfer; challenge resources on other hosts
                    # are left to the provider's browser service.
                    if not binary:
                        page.route('**/*', lambda route: route.abort()
                                   if route.request.resource_type in ('image', 'media', 'font')
                                   and urlsplit(route.request.url).hostname == urlsplit(url).hostname
                                   else route.continue_())
                    phase = 'navigate'
                    response = page.goto(transport_url(url), wait_until='domcontentloaded', timeout=60_000)
                    phase = 'content'
                    if binary:
                        # A 202 HTML response can be a JS challenge followed by
                        # navigation to the original image. Never use that HTML
                        # (or a screenshot/subresource) as a listing photograph.
                        if response and response.status not in (404, 410, 429) and (
                                response.status != 200 or not response.headers.get('content-type', '').lower().startswith('image/')):
                            response = image_responses[-1] if image_responses else page.wait_for_event(
                                'response', predicate=main_image, timeout=30_000)
                        if not response or response.status != 200:
                            raise BrowserFailure('browser_source_http_' + str(response.status if response else 0))
                        if not response.headers.get('content-type', '').lower().startswith('image/'):
                            raise BrowserFailure('browser_image_response_not_image')
                        final = page.url
                        if urlsplit(final).hostname not in self.allowed_hosts or urlsplit(final).scheme != 'https':
                            raise BrowserFailure('browser_redirect_host_invalid')
                        data = response.body()
                        if len(data) > self.max_body:
                            raise BrowserFailure('browser_response_too_large')
                        return data, final, 'brightdata_browser_api'
                    return self.read_page(page, url, response)
                finally:
                    browser.close()
        except BrowserFailure:
            raise
        except Exception as exc:
            raise self.classify(exc, phase) from None

    def get_image(self, url):
        return self.get(url, binary=True)
