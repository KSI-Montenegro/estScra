"""Photo-quality checks: thumbnails, phone screenshots and black-bar photos are not released, and a
listing does not count the same picture twice (Dec 12 2026 photo report from GRADEN)."""
import hashlib
import io
import tempfile
import unittest
from collections import Counter
from pathlib import Path

import numpy as np
from PIL import Image

import photo_quality as pq
from watermark_policy import POLICY, attach_photos, listing_summary


def scene(width, height, seed=1):
    """A textured photo-like image; each seed gives a different picture."""
    rng = np.random.default_rng(seed)
    coarse = rng.integers(40, 230, (6, 8, 3)).astype(np.uint8)  # the picture's layout
    base = np.asarray(Image.fromarray(coarse).resize((width, height), Image.Resampling.BICUBIC), dtype=np.int16)
    pixels = base + rng.integers(-20, 20, (height, width, 3))
    return Image.fromarray(np.clip(pixels, 0, 255).astype(np.uint8))


def encode(image):
    out = io.BytesIO()
    image.save(out, 'WEBP', quality=90)
    return out.getvalue()


def framed(photo, width, height, top, left):
    """`photo` pasted into a black canvas."""
    canvas = Image.new('RGB', (width, height))
    canvas.paste(photo, (left, top))
    return canvas


def measure(image):
    data = encode(image)
    digest = hashlib.sha256(data).hexdigest()
    return pq.analyze(data, digest), digest


def row(number, image=None, source=None, ready=True, **extra):
    """A source photo row as the catalog stores it, checked and clean, measured when `image` is given."""
    r = {'image_number': number, 'source_sha256': source or f'source-{number}', 'ready_for_listing': ready,
         'active_url': f'https://cdn.example/{number}.webp', 'selected_version': 'source',
         'watermark_analysis': {'policy': POLICY, 'source_sha256': source or f'source-{number}', 'status': 'clean'}}
    if image is not None:
        r['photo_quality'], r['optimized_sha256'] = measure(image)
        r['dimensions'] = list(image.size)
    r.update(extra)
    return r


class Measurement(unittest.TestCase):
    def test_a_normal_photo_has_no_issues(self):
        r = row(1, scene(1600, 1200))
        self.assertEqual(pq.issues(r), [])
        self.assertLess(r['photo_quality']['black_bar_share'], .01)

    def test_thumbnails_below_graden_minimum_are_flagged(self):
        for size in ((250, 162), (281, 500), (480, 360)):
            self.assertIn('below_minimum_size', pq.issues(row(1, scene(*size))), size)
        self.assertNotIn('below_minimum_size', pq.issues(row(1, scene(500, 320))))

    def test_size_is_judged_from_recorded_dimensions_before_measurement(self):
        self.assertEqual(pq.issues({'dimensions': [281, 500]}), ['below_minimum_size'])
        self.assertEqual(pq.issues({'dimensions': [1600, 1200]}), [])

    def test_a_small_photo_inside_black_bars_is_held(self):
        image = framed(scene(900, 500), 1080, 2340, 900, 90)
        q = row(1, image)['photo_quality']
        self.assertGreater(q['black_bar_share'], .5)
        self.assertIn('black_bars', pq.issues(row(1, image)))

    def test_thin_letterbox_bars_are_not_held(self):
        image = framed(scene(1400, 1200), 1600, 1200, 0, 100)
        self.assertNotIn('black_bars', pq.issues(row(1, image)))

    def test_dark_textured_edges_are_not_bars(self):
        night = np.asarray(scene(1600, 1200)).copy()
        night[:400] = np.random.default_rng(2).integers(0, 40, (400, 1600, 3))  # dark, noisy sky
        self.assertEqual(row(1, Image.fromarray(night))['photo_quality']['black_bar_sides'][0], 0)

    def test_tall_photo_without_a_status_band_is_not_a_screenshot(self):
        self.assertEqual(pq.issues(row(1, scene(1440, 3248))), [])

    def test_tall_image_with_a_black_status_band_is_a_screenshot(self):
        image = framed(scene(1080, 2200), 1080, 2340, 140, 0)
        self.assertIn('phone_screenshot', pq.issues(row(1, image)))

    def test_a_measurement_of_another_file_is_ignored(self):
        r = row(1, scene(281, 500))
        r['optimized_sha256'] = 'other'
        r['dimensions'] = [1600, 1200]
        self.assertEqual(pq.measured(r), {})
        self.assertEqual(pq.issues(r), [])

    def test_cleaned_rows_are_measured_against_the_cleaned_file(self):
        r = {'selected_version': 'cleaned', 'cleaned_url': 'https://cdn.example/c.webp',
             'repair_output_sha256': 'clean-hash', 'optimized_sha256': 'source-hash'}
        self.assertEqual(pq.released_sha(r), 'clean-hash')


class Duplicates(unittest.TestCase):
    def test_exact_copy_under_another_number_is_dropped(self):
        rows = [row(1, scene(1600, 1200, 1), source='same'), row(2, scene(1600, 1200, 2)),
                row(3, scene(1600, 1200, 1), source='same')]
        pq.mark_duplicates(rows, lambda r: True)
        self.assertEqual([r.get('duplicate_of') for r in rows], [None, None, 1])

    def test_near_copy_with_different_bytes_is_dropped(self):
        a = scene(1600, 1200, 1)
        b = a.resize((1500, 1125))  # same picture, re-encoded at another size
        rows = [row(1, a), row(2, scene(1600, 1200, 7).transpose(Image.Transpose.FLIP_LEFT_RIGHT)), row(3, b)]
        pq.mark_duplicates(rows, lambda r: True)
        self.assertEqual(rows[2].get('duplicate_of'), 1)
        self.assertIsNone(rows[1].get('duplicate_of'))

    def test_a_held_photo_does_not_hide_its_copy(self):
        rows = [row(1, scene(1600, 1200, 1), source='same'), row(2, scene(1600, 1200, 1), source='same')]
        pq.mark_duplicates(rows, lambda r: r['image_number'] != 1)
        self.assertEqual([r.get('duplicate_of') for r in rows], [None, None])

    def test_marks_are_recomputed(self):
        rows = [row(1, scene(1600, 1200, 1), source='same'), row(2, scene(1600, 1200, 1), source='same')]
        rows[0]['duplicate_of'] = 2
        pq.mark_duplicates(rows, lambda r: True)
        self.assertEqual([r.get('duplicate_of') for r in rows], [None, 1])


class FeedCounts(unittest.TestCase):
    def test_duplicates_and_thumbnails_do_not_count_toward_three_ready_photos(self):
        rows = [row(1, scene(1600, 1200, 1), source='same'), row(2, scene(1600, 1200, 1), source='same'),
                row(3, scene(281, 500, 3)), row(4, scene(1600, 1200, 4))]
        out = attach_photos({'property_key': 'oglasi_1', 'image_urls': ['a', 'b', 'c', 'd']}, {'images': rows})
        self.assertEqual(out['image_urls'], ['https://cdn.example/1.webp', 'https://cdn.example/4.webp'])
        self.assertEqual(out['ready_photo_count'], 2)
        self.assertFalse(out['photos_ready_for_publication'])
        photos = {p['image_number']: p for p in out['photos']}
        self.assertEqual(photos[2]['quality_issues'], ['duplicate'])
        self.assertEqual(photos[3]['quality_issues'], ['below_minimum_size'])
        self.assertEqual([p['ready_for_listing'] for p in out['photos']], [True, False, False, True])
        # The stored rows keep their pipeline readiness; only the feed copy says what is released.
        self.assertTrue(all(r['ready_for_listing'] for r in rows))

    def test_three_usable_photos_are_ready(self):
        rows = [row(n, scene(1600, 1200, n)) for n in (1, 2, 3)]
        self.assertTrue(listing_summary(rows, 3)['photos_ready_for_publication'])


class Worker(unittest.TestCase):
    def worker(self, output):
        from process_photos import PhotoWorker
        w = object.__new__(PhotoWorker)
        w.output, w.counts, w.downloader = Path(output), Counter(), type('D', (), {'hosts': set()})()
        return w

    def test_measure_reads_the_local_released_copy(self):
        data = encode(scene(281, 500))
        digest = hashlib.sha256(data).hexdigest()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'ready/properties/patuljak/1/source/001-x.webp'
            path.parent.mkdir(parents=True)
            path.write_bytes(data)
            w = self.worker(tmp)
            r = {'active_url': 'https://pub.example/properties/patuljak/1/source/001-x.webp', 'optimized_sha256': digest}
            self.assertTrue(w.measure(r))
            self.assertEqual(r['photo_quality']['width'], 281)
            self.assertFalse(w.measure(r))  # already measured

    def test_measure_skips_a_file_with_other_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'ready/properties/patuljak/1/source/001-x.webp'
            path.parent.mkdir(parents=True)
            path.write_bytes(encode(scene(600, 400)))
            w = self.worker(tmp)
            r = {'active_url': 'https://pub.example/properties/patuljak/1/source/001-x.webp', 'optimized_sha256': 'f' * 64}
            self.assertFalse(w.measure(r))
            self.assertNotIn('photo_quality', r)


if __name__ == '__main__':
    unittest.main()
