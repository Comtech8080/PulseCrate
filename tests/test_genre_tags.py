import unittest
from unittest.mock import patch
from pulsecrate.metadata import write_audio_tags, inspect_media

class GenreTagsTest(unittest.TestCase):
    def test_write_comma_separated_and_clear(self):
        class Media(dict):
            tags = True
            def save(self): pass
        media = Media(genre=["Old"])
        with patch("mutagen.File", return_value=media):
            self.assertTrue(write_audio_tags("song.mp3", {"genres":["Pop","Dance","House"]}))
            self.assertEqual(media["genre"], ["Pop, Dance, House"])
            write_audio_tags("song.mp3", {"title":"Song"})
            self.assertEqual(media["genre"], ["Pop, Dance, House"])
            write_audio_tags("song.mp3", {"genres":[]})
            self.assertNotIn("genre", media)

    def test_read_comma_separated_and_legacy(self):
        info = {"format":{"tags":{"genre":"Pop, Dance; House|Rock"}}, "streams":[]}
        with patch("pulsecrate.metadata.ffprobe", return_value=info), patch("pulsecrate.metadata.detect_bpm", return_value=(None,0)):
            self.assertEqual(inspect_media("song.mp3")["genres"], ["Pop","Dance","House","Rock"])
