"""Delete the R2 photos of ads the owner confirmed sold/rented/closed (owner_removed.py list).

Dry run by default: prints what would be deleted and the size. --apply deletes (permanent).
Refuses to delete while any live feed still lists one of these ads (photo catalog, daily
photo feed, listings feed), or while any other live ad points at one of these photo folders.
Only objects under properties/<source>/<id>/ of the listed ads are touched. Prints no secrets.
"""
import argparse
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
import owner_removed

POINTERS = {
    'photo catalog': ('graden-imports/property-photos/latest.json', 'catalog_url'),
    'daily photo feed': ('graden-imports/property-photos/daily/latest.json', 'listings_with_photos.json'),
    'listings feed': ('graden-imports/listings/latest.json', 'listings.json'),
}


def env():
    for line in (ROOT / '.env').read_text(encoding='utf-8').splitlines():
        m = re.match(r'^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$', line)
        if m and not line.lstrip().startswith('#') and m.group(2):
            os.environ.setdefault(m.group(1), m.group(2).strip('"\''))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--apply', action='store_true', help='really delete (permanent)')
    args = p.parse_args()
    env()
    import boto3
    s3 = boto3.client('s3', endpoint_url=os.environ['R2_ENDPOINT_URL'], region_name='auto',
                      aws_access_key_id=os.environ['R2_ACCESS_KEY_ID'],
                      aws_secret_access_key=os.environ['R2_SECRET_ACCESS_KEY'])
    bucket, public = os.environ['R2_BUCKET_NAME'], os.environ['R2_PUBLIC_BASE_URL'].rstrip('/') + '/'
    ads = owner_removed.load()
    if not ads:
        print('No owner-confirmed ads imported; nothing to do.')
        return 0
    prefixes = {}
    for key in ads:
        source, ident = key.split('_', 1)
        if source not in ('patuljak', 'estitor', 'realitica', 'oglasi') or not ident.isdigit():
            raise SystemExit('refusing: unexpected key ' + key)
        prefixes[key] = f'properties/{source}/{ident}/'

    def get(key):
        return s3.get_object(Bucket=bucket, Key=key)['Body'].read()

    # 1. No live feed may still list these ads, or link into their folders.
    blocked = []
    for name, (pointer_key, field) in POINTERS.items():
        pointer = json.loads(get(pointer_key))
        url = pointer.get(field) or pointer.get('assets', {}).get(field)
        if not url or not url.startswith(public):
            raise SystemExit(f'refusing: cannot resolve the {name} ({pointer_key})')
        text = get(url[len(public):]).decode('utf-8')
        data = json.loads(text)
        rows = data.get('properties', data) if isinstance(data, dict) else data
        listed = set(rows) if isinstance(rows, dict) else {r.get('property_key') for r in rows if isinstance(r, dict)}
        still = sorted(listed & set(ads))
        linked = sorted(k for k, pre in prefixes.items() if (public + pre) in text and k not in still)
        print(f'{name}: {url[len(public):]} lists {len(listed)} ads; still lists {len(still)} of the confirmed ads;'
              f' {len(linked)} other links into their folders')
        if still or linked:
            blocked.append(name)
    if blocked:
        print('NOT DELETING: publish feeds without these ads first (' + ', '.join(blocked) + ').')
        return 2

    # 2. List exactly their photo folders.
    objects = []
    for key, pre in sorted(prefixes.items()):
        for page in s3.get_paginator('list_objects_v2').paginate(Bucket=bucket, Prefix=pre):
            objects += [(o['Key'], o['Size']) for o in page.get('Contents', [])]
    assert all(any(k.startswith(pre) for pre in prefixes.values()) for k, _ in objects)
    total = sum(s for _, s in objects)
    print(f'{len(objects)} objects, {total / 1e6:.1f} MB in {len(prefixes)} ad folders')
    if not args.apply:
        print('Dry run: nothing deleted. Re-run with --apply to delete permanently.')
        return 0

    deleted = 0
    for i in range(0, len(objects), 500):
        batch = objects[i:i + 500]
        r = s3.delete_objects(Bucket=bucket, Delete={'Objects': [{'Key': k} for k, _ in batch], 'Quiet': True})
        if r.get('Errors'):
            raise SystemExit(f'stopped: {len(r["Errors"])} delete errors in batch {i // 500 + 1}; {deleted} deleted so far')
        deleted += len(batch)
    stamp = datetime.now(timezone.utc).isoformat()
    for key in ads:
        ads[key]['photos_deleted_at'] = stamp
    owner_removed.PATH.write_text(json.dumps({'schema_version': 1, 'ads': ads}, indent=1, ensure_ascii=False), encoding='utf-8')
    log = ROOT / 'logs' / 'owner-removed-deletions.csv'
    new = not log.exists()
    with log.open('a', encoding='utf-8') as f:
        if new:
            f.write('deleted_at,object_key,bytes\n')
        f.writelines(f'{stamp},{k},{s}\n' for k, s in objects)
    print(f'DELETED {deleted} objects, {total / 1e6:.1f} MB')
    return 0


if __name__ == '__main__':
    sys.exit(main())
