"""Ads the owner confirmed as sold, rented or closed in GRADEN's CRM.

The GRADEN ops side sends the list (portal ad URL | what | date). Import it with
    python owner_removed.py --import crm-not-available-YYYY-MM-DD.md
It is kept in runtime/ (git-ignored, CRM data). Every stage drops these ads: they
are never scraped, queued for photos, exported or published again. Their R2
photos are deleted separately by delete_owner_removed.py (after showing sizes).
Nothing else counts as proof an ad is gone: portal checks and age never do.
"""
import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
PATH = HERE / 'runtime' / 'owner_confirmed_unavailable.json'
STATUS = 'owner_confirmed_unavailable'


def load(path=PATH):
    path = Path(path)
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding='utf-8'))
    if data.get('schema_version') != 1 or not isinstance(data.get('ads'), dict):
        raise ValueError('owner_confirmed_unavailable.json has an unexpected format')
    return data['ads']


def keys(path=PATH):
    return frozenset(load(path))


def parse_crm_list(text):
    """Only the 'CONFIRMED NOT AVAILABLE' section; KEEP sections are ignored."""
    sys.path.insert(0, str(HERE.parent))
    import collect_images as galleries
    ads, section = {}, None
    for line in text.splitlines():
        if line.startswith('CONFIRMED NOT AVAILABLE'):
            section = 'confirmed'
            continue
        if re.match(r'^(Also )?KEEP', line):
            section = None
            continue
        if section != 'confirmed':
            continue
        parts = [p.strip() for p in line.split('|')]
        if not parts[0].startswith('https://'):
            continue
        source, ident = galleries.identify(parts[0])
        ads[source + '_' + ident] = {'url': parts[0], 'what': parts[1] if len(parts) > 1 else '',
                                     'date_confirmed': parts[2] if len(parts) > 2 else ''}
    return ads


def import_list(md_path, path=PATH):
    new = parse_crm_list(Path(md_path).read_text(encoding='utf-8'))
    if not new:
        raise ValueError('No confirmed ads found in ' + str(md_path))
    ads = load(path)
    added = [k for k in new if k not in ads]
    stamp = datetime.now(timezone.utc).isoformat()
    for k, v in new.items():
        ads.setdefault(k, {**v, 'imported_at': stamp, 'imported_from': Path(md_path).name})
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps({'schema_version': 1, 'ads': ads}, indent=1, ensure_ascii=False), encoding='utf-8')
    tmp.replace(path)
    return added, len(ads)


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--import', dest='md', required=True, help='CRM list (markdown) from the GRADEN ops session')
    a = p.parse_args()
    added, total = import_list(a.md)
    print(f'owner-confirmed unavailable: {len(added)} new, {total} in total')
