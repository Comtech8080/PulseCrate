import unittest
from pulsecrate.genre_detection import MusicBrainzGenreDetector, clean_title

class CatalogueMatchingTest(unittest.TestCase):
    def test_dj_suffixes(self):
        self.assertEqual(clean_title("Jump On It (Clean) (Extended)"), "Jump On It")
        self.assertEqual(clean_title("Higher - Radio Edit"), "Higher")

    def test_exact_primary_artist_and_title_without_feature_credit(self):
        self.assertGreaterEqual(MusicBrainzGenreDetector._candidate_score("Santana", "Maria Maria", ["Wyclef Jean"], "Santana", "Maria Maria"), 80)
        self.assertEqual(MusicBrainzGenreDetector._candidate_score("Santana", "Maria Maria", [], "Unrelated", "Maria Maria"), 0)

    def test_single_genre_is_not_discarded(self):
        detector = MusicBrainzGenreDetector()
        detector.settings = {"genre_deezer": False, "genre_musicbrainz": False}
        detector._get_itunes = lambda *args: {"results": [{"artistName": "Santana", "trackName": "Maria Maria", "primaryGenreName": "Pop", "releaseDate": "1999-01-01"}]}
        result = detector.detect("Santana", "Maria Maria")
        self.assertEqual(result["status"], "found")
        self.assertEqual(result["genres"][0]["name"], "Pop")
