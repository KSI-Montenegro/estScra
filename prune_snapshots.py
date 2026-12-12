"""Prune old estScra snapshot folders from the R2 bucket graden-property-photos.

Dry run by default: prints what it would delete and the total size, deletes nothing.
    python prune_snapshots.py            # dry run
    python prune_snapshots.py --apply    # delete, in batches of at most 500 keys

Deletes ONLY keys matching  graden-imports/(listings|property-photos|property-photos/daily)/<24 hex>/<file>
whose snapshot id is not kept. Kept, always:
  - the ids the three live latest.json files point to (re-read at start AND again right before deleting)
  - the 3 newest snapshots of each kind (by newest LastModified in the folder)
  - the ids the GRADEN database names as a lead's source (KEEP_REFERENCED below, checked 2026-11-17)
Never lists or touches anything else in the bucket (properties/, drafts/, the site's photo folders,
latest.json files).

Credentials: read from the environment / .env in the repo root, the same way daily_scraper/photo_catalog.py
builds its R2Store. Set R2_ENDPOINT (https://<account>.r2.cloudflarestorage.com), R2_ACCESS_KEY_ID,
R2_SECRET_ACCESS_KEY; adjust ENV_NAMES if the repo uses other names. Never print them.
"""
import argparse
import json
import os
import re
import sys
import urllib.request

BUCKET = 'graden-property-photos'
PUBLIC = 'https://pub-f3c0e65ac46b487d83f5dfb93b1c90b8.r2.dev/'
# kind -> folder. 'daily' (the daily photo feed GRADEN imports) was added 2026-12-12 with the user's OK,
# when its ~90 old versions (7 GB) filled the 15 GB budget. A patched daily/latest.json can name files in
# more than one version folder; live_ids keeps every one it names.
KINDS = {'listings': 'graden-imports/listings/', 'property-photos': 'graden-imports/property-photos/',
         'daily': 'graden-imports/property-photos/daily/'}
KEY_RE = re.compile(r'^graden-imports/(listings|property-photos|property-photos/daily)/([0-9a-f]{24})/[^/]+$')
KIND_OF = {'listings': 'listings', 'property-photos': 'property-photos', 'property-photos/daily': 'daily'}
KEEP_NEWEST = 3
# Named as a lead's source in the GRADEN database (outreach_leads.import_data.provenance.feed and
# outreach_leads.scraper.feed). Labels only, never fetched, but kept as the audit trail (about 0.1 GB).
KEEP_REFERENCED = {
    'adeb8ac996d0acaf0402123a', '6aabe5502b6e7bb9189b4a9c', '8882a78b545ce2e14ad64cd2', '82f6238cef1eb412620fe826',
    'ef3bbacda5e240cb071dc5ca', 'b320a63f00918398e3a407e6',
    # Audit evidence linked from committed scraper-repo docs (no code fetches them; kept so links stay valid):
    '3dcbcb4ba17dfe04abb49eea',  # daily_scraper/watermark_incident_validation.json report_assets (WORKFLOW_HANDOFF.md)
    '7c21bbf14787264a89debaec',  # property_photo_pipeline/reports/publication.json
    'f5bd0690c5dcea2a1da72f3f',  # daily_scraper/oglasi_validation.json phone_match_report_url
}
ENV_NAMES = {'endpoint': 'R2_ENDPOINT_URL', 'key': 'R2_ACCESS_KEY_ID', 'secret': 'R2_SECRET_ACCESS_KEY'}
BATCH = 500


def live_ids(s3):
    """The snapshot ids both latest.json files point to right now (read via S3; the public r2.dev URL
    returns 403 to Python's default user agent)."""
    ids = set()
    for kind, folder in KINDS.items():
        body = s3.get_object(Bucket=BUCKET, Key=folder + 'latest.json')['Body'].read().decode()
        found = set(re.findall(re.escape(folder) + r'([0-9a-f]{24})/', body))
        if not found:
            sys.exit(f'STOP: {kind}/latest.json names no snapshot; refusing to delete anything')
        ids |= found
    return ids


def plan(objects, live):
    """objects: [{'Key','Size','LastModified'}] under graden-imports/. Returns (delete_keys, kept_ids, report)."""
    folders = {}
    for o in objects:
        m = KEY_RE.match(o['Key'])
        if not m:
            continue  # latest.json, daily/, anything not a 24-hex snapshot folder: never touched
        kind, sid = KIND_OF[m.group(1)], m.group(2)
        f = folders.setdefault((kind, sid), {'keys': [], 'size': 0, 'newest': None})
        f['keys'].append(o['Key'])
        f['size'] += o['Size']
        f['newest'] = max(f['newest'], o['LastModified']) if f['newest'] else o['LastModified']
    keep = set(live) | KEEP_REFERENCED
    for kind in KINDS:
        mine = sorted(((sid, f) for (k, sid), f in folders.items() if k == kind), key=lambda x: x[1]['newest'], reverse=True)
        keep |= {sid for sid, _ in mine[:KEEP_NEWEST]}
    delete, report = [], []
    for (kind, sid), f in sorted(folders.items(), key=lambda x: (x[0][0], x[1]['newest'])):
        action = 'KEEP' if sid in keep else 'DELETE'
        report.append((action, kind, sid, len(f['keys']), f['size'], f['newest']))
        if action == 'DELETE':
            delete += f['keys']
    return delete, keep, report


def client():
    import boto3  # pip install boto3
    # Load .env from the repo root (same KEY=VALUE rule as run_daily.ps1); existing env vars win. Never printed.
    env_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), '.env')
    if os.path.exists(env_file):
        with open(env_file, encoding='utf-8') as fh:
            for line in fh:
                m = re.match(r'^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$', line)
                if m and not line.lstrip().startswith('#') and m.group(2):
                    os.environ.setdefault(m.group(1), m.group(2).strip('"\''))
    if os.environ.get('R2_BUCKET_NAME') != BUCKET:
        sys.exit(f'STOP: R2_BUCKET_NAME is not {BUCKET}; refusing to run')
    missing = [v for v in ENV_NAMES.values() if not os.environ.get(v)]
    if missing:
        sys.exit(f'Missing env vars: {", ".join(missing)} (see ENV_NAMES)')
    return boto3.client('s3', endpoint_url=os.environ[ENV_NAMES['endpoint']], region_name='auto',
                        aws_access_key_id=os.environ[ENV_NAMES['key']], aws_secret_access_key=os.environ[ENV_NAMES['secret']])


def list_snapshots(s3):
    out = {}
    for folder in KINDS.values():  # daily/ sits inside property-photos/: dedupe by key
        for page in s3.get_paginator('list_objects_v2').paginate(Bucket=BUCKET, Prefix=folder):
            out.update({o['Key']: o for o in page.get('Contents', [])})
    return list(out.values())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--apply', action='store_true', help='actually delete (default: dry run)')
    args = ap.parse_args()
    s3 = client()
    live = live_ids(s3)
    delete, keep, report = plan(list_snapshots(s3), live)
    for action, kind, sid, n, size, newest in report:
        print(f'{action:6} {kind:15} {sid} {n:3} files {size / 1e6:9.1f} MB  {newest:%Y-%m-%d %H:%M}')
    total = sum(r[4] for r in report if r[0] == 'DELETE')
    print(f'\nlive: {sorted(live)}')
    print(f'delete: {sum(r[0] == "DELETE" for r in report)} folders, {len(delete)} files, {total / 1e9:.2f} GB')
    if not args.apply:
        print('dry run: nothing deleted. Re-run with --apply.')
        return
    if live_ids(s3) != live:
        sys.exit('STOP: a latest.json moved during the run. Nothing deleted; run again.')
    assert all(KEY_RE.match(k) and KEY_RE.match(k).group(2) not in keep for k in delete)
    for i in range(0, len(delete), BATCH):
        part = delete[i:i + BATCH]
        r = s3.delete_objects(Bucket=BUCKET, Delete={'Objects': [{'Key': k} for k in part], 'Quiet': True})
        if r.get('Errors'):
            sys.exit(f'STOP: {len(r["Errors"])} errors in batch {i // BATCH + 1}: {r["Errors"][:3]}')
        print(f'deleted {i + len(part)}/{len(delete)}')
    print('done')


if __name__ == '__main__':
    main()
