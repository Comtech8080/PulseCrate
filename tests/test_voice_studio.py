import tempfile
import unittest
from pathlib import Path
from pulsecrate.voice_studio import VoiceStudio, bounded

class VoiceStudioTests(unittest.TestCase):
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
