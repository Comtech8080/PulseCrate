import unittest
from unittest.mock import patch, Mock
import sys
from types import ModuleType
from pulsecrate.metadata import write_audio_tags, inspect_media, normalize_embedded_genre

def mock_mutagen(media):
    module = ModuleType("mutagen")
    module.File = Mock(return_value=media)
    easyid3 = ModuleType("mutagen.easyid3")
    easyid3.EasyID3 = Mock()
    module.easyid3 = easyid3
    return patch.dict(sys.modules, {"mutagen": module, "mutagen.easyid3": easyid3})

class GenreTagsTest(unittest.TestCase):
    def test_write_comma_separated_and_clear(self):
        class Media(dict):
            tags = True
            def save(self): pass
        media = Media(genre=["Old"])
        with mock_mutagen(media):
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

    def test_normalize_existing_genre(self):
        class Media(dict):
            tags = True
            saves = 0
            def save(self): self.saves += 1
        media = Media(genre=["Pop; Dance", "House|Pop"], title=["Keep"])
        with mock_mutagen(media):
            self.assertEqual(normalize_embedded_genre("song.mp3"), ("fixed", ["Pop","Dance","House"]))
            self.assertEqual(media["genre"], ["Pop, Dance, House"])
            self.assertEqual(media["title"], ["Keep"])
            self.assertEqual(normalize_embedded_genre("song.mp3")[0], "unchanged")
            self.assertEqual(media.saves, 1)

    def test_hip_hop_aliases(self):
        from pulsecrate.metadata import canonical_genres
        self.assertEqual(canonical_genres(["Hip Hop", "HIP-HOP", "hiphop", "Rap"]), ["Hip-Hop", "Rap"])
        self.assertEqual(canonical_genres(["Hip-Hop Rap"]), ["Hip-Hop", "Rap"])
        self.assertEqual(canonical_genres(["Rap Hip Hop"]), ["Rap", "Hip-Hop"])
        self.assertEqual(canonical_genres(["Hip Hop Soul", "Pop"]), ["Hip Hop Soul", "Pop"])

    def test_euro_dance_aliases(self):
        from pulsecrate.metadata import canonical_genres
        self.assertEqual(canonical_genres(["EuroDance", "euro-dance", "EURO DANCE", "Pop"]), ["Euro Dance", "Pop"])
        self.assertEqual(canonical_genres(["Euro Dance Classics"]), ["Euro Dance Classics"])
