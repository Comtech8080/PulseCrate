import unittest
from pulsecrate.xtendamix_history import parse_page,match_status,BASE
class HistoryTest(unittest.TestCase):
    def test_parse(self):
        page='<table><tr><th>Artist</th><th>Title</th><th>Downloaded date</th></tr><tr><td>Artist</td><td><a href="/videos/ID/abcdefabcdefabcdefabcdef/download?ver=k">Song</a></td><td>2022-06-15</td></tr></table><a href="/download/page/2">Next</a>'
        rows,pages=parse_page(page,BASE,{"k":"CE"})
        self.assertEqual(rows[0]["original_download_date"],"2022-06-15")
        self.assertEqual(rows[0]["quality"],"1080p")
        self.assertIn(BASE+"/page/2",pages)
        self.assertEqual(match_status(rows[0],[{"artist":"Artist","title":"Song (Clean Extended)","media_type":"video"}]),"found")
        self.assertEqual(match_status(rows[0],[{"artist":"Artist","title":"Song (Clean Single)","media_type":"video"}]),"missing")
