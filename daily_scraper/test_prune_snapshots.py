import sys, unittest
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import prune_snapshots as ps


def obj(key, day):
    return {'Key': key, 'Size': 10, 'LastModified': datetime(2026, 12, 1) + timedelta(days=day)}


class DailyFeedPruning(unittest.TestCase):
    def test_daily_versions_keep_live_and_newest(self):
        ids = [f'{i:024x}' for i in range(8)]
        D = 'graden-imports/property-photos/daily/'
        objects = [obj(D + sid + '/listings_with_photos.json', i) for i, sid in enumerate(ids)]
        objects += [obj(D + 'latest.json', 9), obj('graden-imports/property-photos/latest.json', 9),
                    obj('properties/oglasi_1/1.webp', 0), obj('graden-imports/property-photos/daily/x/y/z.json', 0)]
        # a patched pointer names files in two versions: an old one and the newest
        delete, keep, report = ps.plan(objects, {ids[1], ids[7]})
        self.assertEqual({k.split('/')[3] for k in delete}, {ids[0], ids[2], ids[3], ids[4]})
        self.assertTrue(all(k.startswith(D) and ps.KEY_RE.match(k) for k in delete))
        self.assertEqual({r[1] for r in report}, {'daily'})

    def test_photo_snapshots_are_not_confused_with_daily(self):
        P = 'graden-imports/property-photos/'
        objects = [obj(P + f'{i:024x}/properties.json', i) for i in range(5)]
        objects += [obj(P + 'daily/' + f'{i + 100:024x}/a.json', i) for i in range(5)]
        delete, _, report = ps.plan(objects, set())
        kinds = {(r[1], r[0]) for r in report}
        self.assertIn(('property-photos', 'DELETE'), kinds)
        self.assertIn(('daily', 'DELETE'), kinds)
        self.assertEqual(len(delete), 4)  # 2 of each kind beyond the 3 newest


if __name__ == '__main__':
    unittest.main()
