"""Check or switch the Bright Data account the scraper uses. Never prints the API key or zone passwords.

    python brightdata_setup.py --check                 # is the key in .env usable? (exit 0 ok, 2 not usable)
    python brightdata_setup.py --key NEW_KEY           # switch accounts: create missing zones, test, save to .env

The scraper needs two zones in the account:
  BRIGHTDATA_ZONE          a Web Unlocker zone   (plain page requests through api.brightdata.com/request)
  BRIGHTDATA_BROWSER_ZONE  a Browser API zone    (a real remote browser; Realitica needs it)
Existing zones of those types are reused; missing ones are created (needs an Admin/Ops key).
Every check is written as one 'BRIGHTDATA ...' line so run_daily.ps1 / the control app can show it.
"""
import argparse
import json
import os
import re
import sys
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent
ENV = ROOT / '.env'
API = 'https://api.brightdata.com'
DEFAULT_NAMES = {'unblocker': 'graden_unlocker', 'browser_api': 'graden_browser'}
TEST_URL = 'https://patuljak.me/'


def read_env():
    values = {}
    if ENV.exists():
        for line in ENV.read_text(encoding='utf-8').splitlines():
            m = re.match(r'^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$', line)
            if m and not line.lstrip().startswith('#'):
                values[m.group(1)] = m.group(2).strip('"\'')
    return values


def write_env(updates):
    """Replace KEY=... lines in place (append missing ones); other lines are kept as they are."""
    lines = ENV.read_text(encoding='utf-8').splitlines() if ENV.exists() else []
    done = set()
    for i, line in enumerate(lines):
        m = re.match(r'^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=', line)
        if m and m.group(1) in updates and not line.lstrip().startswith('#'):
            lines[i] = f'{m.group(1)}={updates[m.group(1)]}'
            done.add(m.group(1))
    lines += [f'{k}={v}' for k, v in updates.items() if k not in done]
    tmp = ENV.parent / '.env.tmp'
    tmp.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    os.replace(tmp, ENV)


class Api:
    def __init__(self, key):
        self.key = key

    def call(self, method, path, params=None, body=None, timeout=60):
        url = API + path + ('?' + urlencode(params) if params else '')
        req = Request(url, method=method, data=None if body is None else json.dumps(body).encode(),
                      headers={'Authorization': 'Bearer ' + self.key, 'Content-Type': 'application/json'})
        try:
            with urlopen(req, timeout=timeout) as r:
                raw = r.read(2_000_000)
                status = r.status
        except HTTPError as e:
            raw, status = e.read(200_000), e.code
        except (URLError, OSError) as e:
            return 0, {'error': type(e).__name__}
        try:
            return status, json.loads(raw) if raw.strip() else {}
        except ValueError:
            return status, {'text': raw.decode('utf-8', 'replace')[:300]}


def say(msg):
    print('BRIGHTDATA ' + msg, flush=True)


def zone_type(api, name):
    status, cfg = api.call('GET', '/zone', {'zone': name})
    return (cfg.get('plan') or {}).get('type') if status == 200 and isinstance(cfg, dict) else None


def find_or_create(api, wanted_type, preferred, zones, create):
    """Return the name of a usable zone of wanted_type, creating one if allowed."""
    names = [z.get('name') for z in zones if isinstance(z, dict) and z.get('name')]
    candidates = ([preferred] if preferred in names else []) + [n for n in names if n != preferred]
    for name in candidates:
        if zone_type(api, name) == wanted_type:
            return name, 'existing'
    if not create:
        return None, 'missing'
    name = DEFAULT_NAMES[wanted_type]
    status, body = api.call('POST', '/zone', body={'zone': {'name': name, 'type': wanted_type},
                                                   'plan': {'type': wanted_type}})
    if status not in (200, 201):
        say(f'ERROR could not create {wanted_type} zone (HTTP {status}): {json.dumps(body)[:300]}')
        return None, 'create_failed'
    return name, 'created'


def test_unlocker(api, zone):
    status, env = api.call('POST', '/request', body={'zone': zone, 'url': TEST_URL, 'format': 'json', 'method': 'GET'},
                           timeout=90)
    if status == 200 and isinstance(env, dict) and env.get('status_code') == 200 and env.get('body'):
        return True, 'page fetched'
    return False, f'HTTP {status} {json.dumps(env)[:200]}'


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--key', help='new API key to switch to (saved to .env only if it works)')
    ap.add_argument('--check', action='store_true', help='only check the key in .env; change nothing')
    ap.add_argument('--no-create', action='store_true', help='never create zones')
    ap.add_argument('--no-test', action='store_true', help='skip the one paid test request')
    args = ap.parse_args()
    env = read_env()
    key = (args.key or env.get('BRIGHTDATA_API_KEY') or '').strip()
    if not key:
        say('ERROR no API key: set BRIGHTDATA_API_KEY in .env or pass --key')
        return 2
    api = Api(key)
    status, acct = api.call('GET', '/status')
    if status in (401, 403):
        say(f'ERROR key rejected (HTTP {status}): wrong or deleted API key')
        return 2
    if status != 200 or not isinstance(acct, dict):
        say(f'ERROR account check failed (HTTP {status})')
        return 2
    if acct.get('status') != 'active':
        say(f"ERROR account {acct.get('customer')} is {acct.get('status')} - usually out of credits. "
            'Top up, or switch to another key (Property Scraper app > Change Bright Data key)')
        return 2
    status, zones = api.call('GET', '/zone/get_active_zones')
    zones = zones if status == 200 and isinstance(zones, list) else []
    create = not (args.check or args.no_create)
    unl, how_u = find_or_create(api, 'unblocker', env.get('BRIGHTDATA_ZONE'), zones, create)
    brw, how_b = find_or_create(api, 'browser_api', env.get('BRIGHTDATA_BROWSER_ZONE'), zones, create)
    say(f"account {acct.get('customer')} active; unlocker zone: {unl or 'NONE'} ({how_u}); "
        f"browser zone: {brw or 'NONE'} ({how_b})")
    if not unl and not brw:
        say('ERROR no usable zone' + ('' if create else ' (run with --key to create them)'))
        return 2
    if not unl:
        # e.g. the account has no payment method, which Web Unlocker zones require. The scraper then sends
        # blocked pages straight to the browser zone (works for every portal, a bit slower per page).
        say(f'WARNING no Web Unlocker zone; using browser zone {brw} for all blocked pages')
    if args.check and ((env.get('BRIGHTDATA_ZONE') or 'none') != (unl or 'none')
                       or (brw and env.get('BRIGHTDATA_BROWSER_ZONE') != brw)):
        say('ERROR .env zone names do not match this account; run: python brightdata_setup.py --key <key>')
        return 2
    if unl and not args.no_test:
        ok, detail = test_unlocker(api, unl)
        say(('OK' if ok else 'ERROR') + f' test request through {unl}: {detail}')
        if not ok:
            return 2
    if not args.check:
        write_env({'BRIGHTDATA_API_KEY': key, 'BRIGHTDATA_ZONE': unl or 'none', 'BRIGHTDATA_BROWSER_ZONE': brw or 'none'})
        say('saved key and zone names to .env')
    if not brw:
        say('WARNING no Browser API zone: Realitica will be skipped')
    return 0


if __name__ == '__main__':
    sys.exit(main())
