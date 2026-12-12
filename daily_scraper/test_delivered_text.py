"""The after-cleaning text check: generic OCR noise away from the cleaned area must not hold a cleaned photo."""
import unittest
from unittest.mock import patch
from process_photos import Detector, cleaned_area, stale_delivered_text_hold, unclassified_text
from test_photos import image_bytes


def word(text, confidence, box):
    return {'text': text, 'confidence': confidence, 'line': '1', 'box_original_pixels': box}


# A stamp in a 320x240 original, as the Oglasi detector reports it.
OGLASI_ORIGINAL = {'result': 'watermark_candidate', 'reason': 'oglasi_calibrated_center', 'hits': [], 'width': 320, 'height': 240,
                   'portal_mask_metadata': {'eligible': True, 'overlay_box_original_pixels': [120, 100, 200, 140]}}
AREA = cleaned_area(OGLASI_ORIGINAL, 'oglasi_1')


class CleanedAreaTextRule(unittest.TestCase):
    def test_weak_noise_away_from_the_cleaned_area_is_ignored(self):
        held, ignored = unclassified_text([word('sss', 70, [5, 5, 30, 20])], AREA, 320, 240)
        self.assertFalse(held)
        self.assertEqual(ignored, 1)

    def test_any_word_in_or_near_the_cleaned_area_still_holds(self):
        self.assertTrue(unclassified_text([word('ogl', 46, [150, 110, 170, 125])], AREA, 320, 240)[0])
        self.assertTrue(unclassified_text([word('ogl', 46, [205, 142, 215, 150])], AREA, 320, 240)[0])  # inside the margin

    def test_strong_text_anywhere_still_holds(self):
        self.assertTrue(unclassified_text([word('Prodaja', 75, [5, 5, 60, 20])], AREA, 320, 240)[0])

    def test_without_a_known_area_any_word_holds(self):
        self.assertEqual(unclassified_text([word('sss', 46, [5, 5, 30, 20])]), (True, 0))

    def test_area_scales_to_a_resized_delivered_photo(self):
        # Delivered at half size: the stamp area is now [60,50,100,70].
        self.assertTrue(unclassified_text([word('ogl', 46, [70, 55, 90, 65])], AREA, 160, 120)[0])
        self.assertFalse(unclassified_text([word('ogl', 46, [2, 100, 20, 115])], AREA, 160, 120)[0])

    def test_area_is_only_known_for_a_single_located_mark(self):
        self.assertEqual(AREA['box'], [120., 100., 200., 140.])
        ineligible = {**OGLASI_ORIGINAL, 'portal_mask_metadata': {'eligible': False}}
        self.assertIsNone(cleaned_area(ineligible, 'oglasi_1'))
        other_brand = {**OGLASI_ORIGINAL, 'hits': [{'brand': 'estitor'}]}
        self.assertIsNone(cleaned_area(other_brand, 'oglasi_1'))
        self.assertIsNone(cleaned_area({'score': .7, 'box': [10, 10, 85, 103], 'width': 800, 'height': 600}, 'patuljak_1'))
        self.assertIsNone(cleaned_area({'score': .9, 'box': [600, 480, 675, 573], 'hits': [{'brand': 'patuljak'}],
                                        'width': 800, 'height': 600}, 'patuljak_1'))
        self.assertIsNone(cleaned_area({}, 'patuljak_1'))

    def test_patuljak_area_covers_the_logo(self):
        logo = [600, 480, 675, 573]
        area = cleaned_area({'score': .9, 'box': logo, 'hits': [], 'width': 800, 'height': 600}, 'patuljak_1')
        self.assertIsNotNone(area)
        a, b, c, d = area['box']
        self.assertTrue(a <= logo[0] and b <= logo[1] and c >= logo[2] and d >= logo[3])


class DeliveredCheck(unittest.TestCase):
    def analyze(self, words, delivered=True):
        with patch('portal_watermarks.build_mask', return_value=(None, {'eligible': False})), \
                patch('process_photos.ocr', return_value=words):
            return Detector().for_property(image_bytes(), 'oglasi', delivered, area=AREA)

    def test_noise_outside_the_stamp_no_longer_holds_a_cleaned_oglasi_photo(self):
        out = self.analyze([word('sss', 70, [5, 5, 30, 20])])
        self.assertEqual(out['reason'], 'oglasi_expected_stamp_not_located')  # becomes sample_passed when delivered
        self.assertEqual(out['scene_text_ignored'], 1)

    def test_text_where_the_stamp_was_still_holds(self):
        self.assertEqual(self.analyze([word('ogl', 50, [150, 110, 170, 125])])['reason'], 'unclassified_text')

    def test_brand_text_anywhere_still_marks_the_photo(self):
        out = self.analyze([word('oglasi.me', 80, [5, 5, 90, 20])])
        self.assertEqual(out['result'], 'watermark_candidate')

    def test_originals_keep_the_strict_rule(self):
        self.assertEqual(self.analyze([word('sss', 70, [5, 5, 30, 20])], delivered=False)['reason'], 'unclassified_text')

    def test_old_holds_are_checked_once_more(self):
        row = {'selected_version': 'cleaned', 'cleaned_url': 'https://cdn.example/c.webp', 'publication_hold': True,
               'error_code': 'residual_mark_or_unclassified_overlay',
               'watermark_analysis': {'analysis': OGLASI_ORIGINAL},
               'delivered_watermark_analysis': {'analysis': {'reason': 'unclassified_text', 'hits': []}}}
        self.assertTrue(stale_delivered_text_hold(row, 'oglasi_1'))
        row['delivered_watermark_analysis']['analysis']['scene_text_ignored'] = 0
        self.assertFalse(stale_delivered_text_hold(row, 'oglasi_1'))
        row['delivered_watermark_analysis']['analysis'] = {'reason': 'unclassified_text', 'hits': [{'brand': 'oglasi'}]}
        self.assertFalse(stale_delivered_text_hold(row, 'oglasi_1'))


class AreaDetector:
    """Clean when told the cleaned area, generic text otherwise (the old rule)."""
    template = None
    def for_property(self, data, source, delivered=False, area=None):
        if area:
            return {'result': 'needs_review', 'reason': 'oglasi_expected_stamp_not_located', 'hits': [], 'scene_text_ignored': 2}
        return {'result': 'needs_review', 'reason': 'unclassified_text', 'hits': []}


class RecordingDownloader:
    api_requests = 0
    def __init__(self, contents): self.contents, self.asked = contents, []
    def get(self, url):
        self.asked.append(url)
        return self.contents[url]


class RecheckInTheRun(unittest.TestCase):
    def test_a_stale_hold_is_rechecked_from_the_edit_alone(self):
        import tempfile
        from pathlib import Path
        import process_photos as p
        from photo_queue import enqueue
        from test_photos import FakeStore, BASE
        from watermark_policy import POLICY, analysis_record
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            original = 'https://slike.oglasi.me/a.jpg'
            state = {'schema_version': 1, 'properties': {}}
            enqueue(state, [{'property_key': 'oglasi_1', 'listing_url': 'https://oglasi.me/1', 'image_urls': [original]}])
            prop = state['properties']['oglasi_1']
            number = str(prop['input_images'][0]['image_number'])
            edit = image_bytes('green'); digest = p.sha(edit)
            cleaned_url = f'{BASE}/properties/oglasi/1/cleaned/001-{digest}.webp'
            prop['images'][number] = {
                'image_number': int(number), 'original_url': original, 'source_sha256': 'src',
                'source_copy_url': BASE + '/properties/oglasi/1/source/001.webp', 'selected_version': 'cleaned',
                'cleaned_url': cleaned_url, 'active_url': cleaned_url, 'repair_output_sha256': digest,
                'upload_confirmed': True, 'pipeline_status': 'needs_review', 'publication_hold': True,
                'ready_for_listing': False, 'error_code': 'residual_mark_or_unclassified_overlay',
                'watermark_analysis': analysis_record(OGLASI_ORIGINAL, 'src'),
                'delivered_watermark_analysis': analysis_record({'result': 'needs_review', 'reason': 'unclassified_text', 'hits': []}, digest)}
            downloader = RecordingDownloader({cleaned_url: edit})
            w = p.PhotoWorker(state, root / 'state.json', root / 'out', FakeStore(), AreaDetector(), downloader, root / 'model.pt')
            w.process(prop)
            row = prop['images'][number]
            self.assertEqual(downloader.asked, [cleaned_url])  # the portal was not asked for the original
            self.assertFalse(row['publication_hold']); self.assertTrue(row['ready_for_listing'])
            self.assertEqual(row['error_code'], '')
            self.assertEqual(row['delivered_watermark_analysis']['status'], 'clean')
            self.assertEqual(prop['phase'], 'complete')
            self.assertEqual(w.counts['edits_released'], 1)
            w.process(prop)  # checked under the new rule: not again
            self.assertEqual(downloader.asked, [cleaned_url])


if __name__ == '__main__':
    unittest.main()
