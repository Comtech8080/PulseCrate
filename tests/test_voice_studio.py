import tempfile
from unittest.mock import patch
import unittest
from pathlib import Path
from pulsecrate.voice_studio import VoiceStudio, bounded
from pulsecrate.voice_install import compatible_python
from types import SimpleNamespace

class VoiceStudioTests(unittest.TestCase):
    def test_preview_does_not_save(self):
        with tempfile.TemporaryDirectory() as tmp:
            studio = VoiceStudio({"data_dir": tmp})
            def fake_run(cmd, timeout, **kwargs):
                Path(cmd[-2] if "voice_worker.py" in str(cmd[1]) else cmd[-1]).write_bytes(b"test-audio")
            studio.runtime.parent.mkdir(parents=True)
            studio.runtime.touch()
            with patch("pulsecrate.voice_studio.shutil.which",return_value="/usr/bin/ffmpeg"), patch.object(studio, "run", side_effect=fake_run):
                self.assertEqual(studio.preview({"kind":"voice","voice":"af_heart"}), b"test-audio")
                self.assertEqual(studio.preview({"kind":"announcement","text":"Hello","preview_job":"a"*32}), b"test-audio")
            self.assertEqual(studio.status()["preview_progress"]["a"*32]["percent"],95)
            self.assertEqual(studio.library(), [])
            self.assertEqual(list(studio.root.glob("voice-preview-*")), [])

    def test_cached_sample(self):
        with tempfile.TemporaryDirectory() as tmp:
            studio = VoiceStudio({"data_dir":tmp})
            path=studio.root/"samples"/"af_heart-drop.mp3"
            path.parent.mkdir()
            path.write_bytes(b"sample")
            self.assertEqual(studio.sample("kokoro","af_heart","drop").read_bytes(),b"sample")
            self.assertIn("drop",studio.engine_info()["kokoro"]["samples"]["af_heart"])
            with self.assertRaises(ValueError):
                studio.sample("kokoro","../bad","drop")

    def test_provider_catalog(self):
        with tempfile.TemporaryDirectory() as tmp:
            studio=VoiceStudio({"data_dir":tmp})
            self.assertTrue({"edge","piper","elevenlabs","azure","google"}.issubset(studio.engine_info()))
            with patch.dict("os.environ",{"PULSECRATE_ELEVENLABS_KEY":"test-secret"}):
                info=studio.engine_info()["elevenlabs"]
                self.assertTrue(info["installed"])
                self.assertNotIn("test-secret",str(info))

    def test_free_provider_notices(self):
        with tempfile.TemporaryDirectory() as tmp:
            studio=VoiceStudio({"data_dir":tmp})
            info=studio.engine_info()
            self.assertIn("noncommercial",info["elevenlabs"]["notice"])
            self.assertIn("turbo",info)
            self.assertFalse(info["edge"]["cloud"])
            with self.assertRaisesRegex(ValueError,"explicit approval"):
                studio.generate({"engine":"elevenlabs","voice":"rachel","text":"hello"})

    def test_python_compatibility(self):
        self.assertFalse(compatible_python(None))
        with patch("pulsecrate.voice_install.subprocess.run", return_value=SimpleNamespace(returncode=1)):
            self.assertFalse(compatible_python("/usr/bin/python3.14"))
        with patch("pulsecrate.voice_install.subprocess.run", return_value=SimpleNamespace(returncode=0)):
            self.assertTrue(compatible_python("/usr/bin/python3.12"))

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
