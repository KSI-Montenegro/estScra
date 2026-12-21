import io
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import brightdata_setup as setup  # noqa: E402


class FakeApi:
    """A Bright Data account with the given zones; create_status answers zone creation."""
    def __init__(self, zones, create_status=201, account_status='active'):
        self.zones, self.create_status, self.account_status, self.created = dict(zones), create_status, account_status, []

    def __call__(self, key):
        self.key = key
        return self

    def call(self, method, path, params=None, body=None, timeout=60):
        if path == '/status':
            return 200, {'status': self.account_status, 'customer': 'hl_test'}
        if path == '/zone/get_active_zones':
            return 200, [{'name': n} for n in self.zones]
        if path == '/zone' and method == 'GET':
            t = self.zones.get(params['zone'])
            return (200, {'plan': {'type': t}}) if t else (404, {})
        if path == '/zone' and method == 'POST':
            if self.create_status in (200, 201):
                self.zones[body['zone']['name']] = body['zone']['type']
                self.created.append(body['zone']['name'])
            return self.create_status, {}
        if path == '/request':
            return 200, {'status_code': 200, 'body': '<html>'}
        raise AssertionError(path)


class SetupTest(unittest.TestCase):
    def setUp(self):
        self.connect = lambda api, zone: (True, 'browser session opened')

    def run_setup(self, api, argv, env_text=''):
        with tempfile.TemporaryDirectory() as d:
            env = Path(d) / '.env'
            env.write_text(env_text, encoding='utf-8')
            out = io.StringIO()
            with patch.object(setup, 'ENV', env), patch.object(setup, 'Api', api), \
                    patch.object(setup, 'test_browser_connect', self.connect), \
                    patch.object(sys, 'argv', ['brightdata_setup.py'] + argv), redirect_stdout(out):
                code = setup.main()
            return code, out.getvalue(), env.read_text(encoding='utf-8')

    def test_fallback_key_is_saved_under_fallback_names(self):
        main = 'BRIGHTDATA_API_KEY=MAIN\nBRIGHTDATA_ZONE=mz\nBRIGHTDATA_BROWSER_ZONE=mb\n'
        code, out, env = self.run_setup(FakeApi({}), ['--key', 'FB', '--fallback'], main)
        self.assertEqual(code, 0, out)
        self.assertIn('BRIGHTDATA_FALLBACK_API_KEY=FB', env)
        self.assertIn('BRIGHTDATA_FALLBACK_ZONE=graden_unlocker', env)
        self.assertIn('BRIGHTDATA_FALLBACK_BROWSER_ZONE=graden_browser', env)
        self.assertIn('BRIGHTDATA_API_KEY=MAIN\nBRIGHTDATA_ZONE=mz\nBRIGHTDATA_BROWSER_ZONE=mb', env)
        self.assertIn('(fallback)', out)
        self.assertNotIn('FB', out)

    def test_check_reads_the_fallback_account(self):
        env_text = 'BRIGHTDATA_API_KEY=MAIN\nBRIGHTDATA_ZONE=none\nBRIGHTDATA_BROWSER_ZONE=none\n' \
                   'BRIGHTDATA_FALLBACK_API_KEY=FB\nBRIGHTDATA_FALLBACK_ZONE=u\nBRIGHTDATA_FALLBACK_BROWSER_ZONE=b\n'
        api = FakeApi({'u': 'unblocker', 'b': 'browser_api'})
        code, out, env = self.run_setup(api, ['--check', '--no-test', '--fallback'], env_text)
        self.assertEqual((code, api.key), (0, 'FB'), out)
        self.assertEqual(env, env_text)

    def test_suspended_fallback_is_reported_as_fallback(self):
        code, out, _ = self.run_setup(FakeApi({}, account_status='suspended'), ['--check', '--fallback'],
                                      'BRIGHTDATA_FALLBACK_API_KEY=FB\n')
        self.assertEqual(code, 2)
        self.assertIn('BRIGHTDATA ERROR (fallback) account hl_test is suspended', out)

    def test_key_without_zone_rights_saves_nothing_and_says_why(self):
        old = 'BRIGHTDATA_API_KEY=OLD\nBRIGHTDATA_ZONE=z\nBRIGHTDATA_BROWSER_ZONE=b\n'
        code, out, env = self.run_setup(FakeApi({}, create_status=403), ['--key', 'NEW'], old)
        self.assertEqual(code, 2)
        self.assertEqual(env, old)
        self.assertIn('needs Admin permission', out)

    def test_blocked_browser_endpoint_makes_the_account_unusable(self):
        # Dec 21: a firewall intercepted wss://brd.superproxy.io, so every browser page failed after a 20 s timeout.
        self.connect = lambda api, zone: (False, 'the network intercepts the connection to brd.superproxy.io')
        env_text = 'BRIGHTDATA_API_KEY=K\nBRIGHTDATA_ZONE=none\nBRIGHTDATA_BROWSER_ZONE=b\n'
        code, out, _ = self.run_setup(FakeApi({'b': 'browser_api'}), ['--check', '--no-test'], env_text)
        self.assertEqual(code, 2)
        self.assertIn('BRIGHTDATA ERROR browser zone b: the network intercepts', out)
        code, out, _ = self.run_setup(FakeApi({'b': 'browser_api'}), ['--check', '--no-test', '--no-connect'], env_text)
        self.assertEqual(code, 0, out)


if __name__ == '__main__':
    unittest.main()
