import unittest
from pulsecrate.db import track_summary, TRACK_SUMMARY_COLUMNS

class TrackSummaryTests(unittest.TestCase):
    def test_summary_excludes_heavy_fields(self):
        row = dict.fromkeys(TRACK_SUMMARY_COLUMNS)
        row.update(id=1, title="Song", approved=1, metadata_conflict=0,
                   genres_json='["Hip-Hop"]', suggested_genres_json='[{"name":"Rock","confidence":90}]')
        result = track_summary(row)
        self.assertEqual(result["genres"], ["Hip-Hop"])
        self.assertEqual(result["suggested_genres"], [{"name":"Rock"}])
        self.assertTrue(result["approved"])
        self.assertNotIn("lookup_evidence", result)
        self.assertNotIn("cues", result)
