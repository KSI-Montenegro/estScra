import json, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'property_photo_pipeline'))
import pipeline


class LockedTargetRetry(unittest.TestCase):
    def test_write_json_waits_for_a_reader_to_let_go(self):
        real, calls = pipeline.os.replace, []
        def flaky(src, dst):
            calls.append(dst)
            if len(calls) < 3:
                raise PermissionError(5, 'Access is denied')
            return real(src, dst)
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(pipeline.os, 'replace', flaky), \
                mock.patch.object(pipeline.time, 'sleep') as sleep:
            path = Path(tmp) / 'photo-state.json'
            pipeline.write_json(path, {'ok': 1})
            self.assertEqual(json.loads(path.read_text(encoding='utf-8')), {'ok': 1})
        self.assertEqual(len(calls), 3)
        self.assertEqual(sleep.call_count, 2)

    def test_a_lock_that_never_clears_still_fails(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(pipeline.os, 'replace', side_effect=PermissionError(5, 'Access is denied')), \
                mock.patch.object(pipeline.time, 'sleep'):
            with self.assertRaises(PermissionError):
                pipeline.atomic_write(Path(tmp) / 'x.bin', b'1')


if __name__ == '__main__':
    unittest.main()
