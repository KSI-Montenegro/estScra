"""Upscaled copies for photos held only for their size (Patuljak serves portrait photos 500 px tall)."""
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
import process_photos as p
import photo_quality as pq
import upscale
from pipeline import sha
from watermark_policy import POLICY, attach_photos
from test_photo_quality import scene, encode


class FakeStore:
    public = 'https://cdn.example.com'
    def __init__(self): self.puts = []
    def snapshot(self): return {'properties': {}}, 'etag'
    def put(self, key, data, mime, metadata=None):
        self.puts.append((key, metadata))
        return self.public + '/' + key


class Doubler:
    """Stands in for the model: a plain resize to the target size."""
    calls = 0
    def upscale(self, data, min_long, min_short):
        self.calls += 1
        image = Image.open(io.BytesIO(data)).convert('RGB')
        size = upscale.target_size(*image.size, min_long, min_short)
        out = io.BytesIO()
        image.resize(size).save(out, 'PNG')
        return out.getvalue(), {'policy': 'fake', 'output_dimensions': list(size)}


class Sizes(unittest.TestCase):
    def test_target_size(self):
        self.assertEqual(upscale.target_size(281, 500, 500, 320), (562, 1000))  # Patuljak portrait
        self.assertEqual(upscale.target_size(300, 180, 500, 320), (600, 360))
        self.assertIsNone(upscale.target_size(150, 100, 500, 320))  # a thumbnail stays held
        width, height = upscale.target_size(140, 230, 500, 320)  # needs 2.29x: just enough, not 2x
        self.assertGreaterEqual(min(width, height), 320)
        self.assertGreaterEqual(max(width, height), 500)

    def test_network_matches_published_layout_and_runs(self):
        with tempfile.TemporaryDirectory() as folder:
            import torch
            weights = Path(folder) / 'm.pth'
            torch.save({'params': upscale.network().state_dict()}, weights)
            config = Path(folder) / 'c.json'
            config.write_text(json.dumps({'file': 'm.pth', 'sha256': sha(weights.read_bytes())}))
            model = upscale.Upscaler(config_path=config)
            png, record = model.upscale(encode(scene(140, 250)), 500, 320)
            self.assertEqual(Image.open(io.BytesIO(png)).size, (320, 572))  # 2.29x: just enough for 320 px
            self.assertEqual(record['input_dimensions'], [140, 250])
            config.write_text(json.dumps({'file': 'm.pth', 'sha256': '0' * 64}))
            with self.assertRaises(ValueError):
                upscale.Upscaler(config_path=config)


def small_row(tmp, image, **extra):
    """A released, checked and clean source photo held only because it is small."""
    data = encode(image)
    digest = sha(data)
    key = f'properties/patuljak/1/source/001-{digest}.webp'
    path = Path(tmp) / 'out' / 'ready' / key
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    row = {'image_number': 1, 'source_sha256': 'src', 'optimized_sha256': digest, 'selected_version': 'source',
           'active_url': FakeStore.public + '/' + key, 'source_copy_url': FakeStore.public + '/' + key,
           'ready_for_listing': True, 'dimensions': list(image.size),
           'watermark_analysis': {'policy': POLICY, 'source_sha256': 'src', 'status': 'clean'},
           'photo_quality': pq.analyze(data, digest)}
    row.update(extra)
    return row


class Worker(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        state = {'schema_version': 1, 'properties': {}}
        self.w = p.PhotoWorker(state, Path(self.tmp.name) / 'state.json', Path(self.tmp.name) / 'out', FakeStore(),
                               None, None, Path(self.tmp.name) / 'model.pt', execute=True)
        self.w.upscaler = Doubler()

    def tearDown(self): self.tmp.cleanup()

    def test_small_clean_photo_gets_an_upscaled_released_copy(self):
        row = small_row(self.tmp.name, scene(281, 500))
        self.assertEqual(pq.issues(row), ['below_minimum_size'])
        self.assertTrue(self.w.upscale('patuljak_1', row))
        self.assertEqual(row['upscaled_dimensions'], [562, 1000])
        self.assertEqual(row['upscaled_from_sha256'], row['optimized_sha256'])
        self.assertTrue(pq.upscaled(row))
        self.assertEqual(pq.released_sha(row), row['upscaled_sha256'])
        self.assertEqual(pq.issues(row), [])  # measured on the upscaled file
        key, meta = self.w.store.puts[0]
        self.assertTrue(key.startswith('properties/patuljak/1/upscaled/001-'))
        self.assertEqual(meta['upscaled-from-sha256'], row['optimized_sha256'])
        self.assertTrue(self.w.publishable_row(row))
        # The feed releases the upscaled file and says so.
        feed = attach_photos({'property_key': 'patuljak_1', 'source_image_urls': ['x']}, {'images': [row]})
        self.assertEqual(feed['image_urls'], [row['upscaled_url']])
        self.assertTrue(feed['photos'][0]['upscaled'])
        self.assertEqual(feed['photos'][0]['upscaled_from_url'], row['active_url'])
        # Done once.
        self.assertFalse(self.w.upscale('patuljak_1', row))
        self.assertEqual(self.w.upscaler.calls, 1)

    def test_copy_is_ignored_once_the_checked_file_changes(self):
        row = small_row(self.tmp.name, scene(281, 500))
        self.w.upscale('patuljak_1', row)
        row.update(selected_version='cleaned', cleaned_url='https://cdn.example.com/c.webp', repair_output_sha256='new')
        self.assertFalse(pq.upscaled(row))
        self.assertEqual(pq.released_url(row), row['active_url'])

    def test_held_or_otherwise_unusable_photos_are_not_upscaled(self):
        cases = {
            'watermark hold': small_row(self.tmp.name, scene(281, 500), publication_hold=True),
            'not checked': small_row(self.tmp.name, scene(281, 500), watermark_analysis={}),
            'thumbnail': small_row(self.tmp.name, scene(150, 100)),
            'big enough': small_row(self.tmp.name, scene(800, 600)),
            'screenshot': small_row(self.tmp.name, Image.fromarray(np.vstack([
                np.zeros((30, 240, 3), np.uint8), np.asarray(scene(240, 470)), np.zeros((30, 240, 3), np.uint8)]))),
        }
        for name, row in cases.items():
            with self.subTest(name):
                self.assertFalse(self.w.upscale('patuljak_1', row))
                self.assertNotIn('upscaled_url', row)
        self.assertEqual(self.w.upscaler.calls, 0)

    def test_missing_model_skips_upscaling_without_failing(self):
        self.w.upscaler = None
        original = upscale.default_upscaler
        upscale.default_upscaler = lambda: None
        try:
            row = small_row(self.tmp.name, scene(281, 500))
            self.assertFalse(self.w.upscale('patuljak_1', row))
            self.assertEqual(self.w.counts['upscaler_not_installed'], 1)
        finally:
            upscale.default_upscaler = original


if __name__ == '__main__':
    unittest.main()
