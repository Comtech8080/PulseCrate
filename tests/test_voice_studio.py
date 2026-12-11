import tempfile
from unittest.mock import patch
import unittest
from pathlib import Path
from pulsecrate.voice_studio import VoiceStudio, bounded

class VoiceStudioTests(unittest.TestCase):
    def test_preview_does_not_save(self):
        with tempfile.TemporaryDirectory() as tmp:
            studio = VoiceStudio({"data_dir": tmp})
            def fake_run(cmd, timeout, **kwargs):
                Path(cmd[-1]).write_bytes(b"test-audio")
            with patch.object(studio, "status", return_value={"ready": True}), patch.object(studio, "run", side_effect=fake_run):
                self.assertEqual(studio.preview({"kind":"voice","voice":"af_heart"}), b"test-audio")
                self.assertEqual(studio.preview({"kind":"announcement","text":"Hello"}), b"test-audio")
            self.assertEqual(studio.library(), [])
            self.assertEqual(list(studio.root.glob("voice-preview-*")), [])

    def test_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            studio = VoiceStudio({"data_dir": tmp})
            self.assertEqual(studio.library(), [])
            self.assertFalse(studio.drive_available())
            for data in ({}, {"text":"test","voice":"bad"}, {"text":"test","pitch":99}):
                with self.assertRaises(ValueError):
                    studio.generate(data)
            for bad in ("../etc/passwd", "a"*31, "a"*33):
                with self.assertRaises(ValueError):
                    studio.clip(bad,"wav")
            with self.assertRaises(ValueError):
                bounded({"speed":"nan"},"speed",1,.7,1.4)

if __name__ == "__main__":
    unittest.main()
