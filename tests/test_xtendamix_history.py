import unittest
from pulsecrate.xtendamix_history import parse_page,match_status,BASE,date_value,history_download_url
class HistoryTest(unittest.TestCase):
    def test_parse(self):
        page='<table><tr><th>Artist</th><th>Title</th><th>Downloaded date</th></tr><tr><td>Artist</td><td><a href="/videos/ID/abcdefabcdefabcdefabcdef/download?ver=k">Song</a></td><td>2022-06-15</td></tr></table><a href="/download/page/2">Next</a>'
        rows,pages=parse_page(page,BASE,{"k":"CE"})
        self.assertEqual(rows[0]["original_download_date"],"2022-06-15")
        self.assertEqual(rows[0]["quality"],"1080p")
        self.assertIn(BASE+"/page/2",pages)
        self.assertEqual(match_status(rows[0],[{"artist":"Artist","title":"Song (Clean Extended)","media_type":"video"}]),"found")
        self.assertEqual(match_status(rows[0],[{"artist":"Artist","title":"Song (Clean Single)","media_type":"video"}]),"missing")

    def test_date_formats(self):
        for value in ("2026-12-12", "Saturday, December 12th, 2026 at 2:09 AM", "12/12/2026 02:09", "12 Dec 2026", "2026-12-12T02:09:00-05:00"):
            self.assertEqual(date_value(value),"2026-12-12",value)
        self.assertEqual(date_value("Unknown"),"")

    def test_history_short_year_order(self):
        values=["Jul 09, '20", "May 31, '21", "Mar 24, '20", "Jul 27, '21", "Aug 07, '21", "Oct 06, '22", "Oct 01, '19"]
        self.assertEqual(sorted(values,key=date_value,reverse=True),[values[i] for i in (5,4,3,1,0,2,6)])
        self.assertEqual(date_value("Jul 09, ’20"),"2020-07-09")

    def test_direct_download_url(self):
        row={"video_id":"abcdefabcdefabcdefabcdef","version":"(Clean) (Extended) (1080)","quality":""}
        self.assertEqual(history_download_url(row),"https://xtendamix.com/videos/ID/abcdefabcdefabcdefabcdef/download?ver=k")
        row["version"]="CE"
        self.assertEqual(history_download_url(row),"")
        row["quality"]="720p"
        self.assertTrue(history_download_url(row).endswith("ver=g"))

    def test_pending_approval(self):
        row={"artist":"Artist","title":"Song","version":"CE"}
        track={"artist":"Artist","title":"Song (Clean Extended)","media_type":"video","approved":0}
        self.assertEqual(match_status(row,[track]),"pending")
        self.assertEqual(match_status(row,[dict(track,approved=1)]),"found")
        self.assertEqual(match_status(row,[dict(track,missing=True)]),"missing")

    def test_match_returns_database_id(self):
        from pulsecrate.xtendamix_history import match_track,library_index
        row={"artist":"Artist","title":"Song","version":"CE"}
        tracks=[{"id":11,"artist":"Artist","title":"Song (Clean Extended)","media_type":"video","approved":0},{"id":22,"artist":"Artist","title":"Song (Clean Extended)","media_type":"video","approved":1},{"id":33,"artist":"Artist","title":"Song (Clean Single)","media_type":"video","approved":1}]
        self.assertEqual(match_track(row,library_index(tracks)),("found",22))
        self.assertEqual(match_track(row,tracks[:1]),("pending",11))
        self.assertEqual(match_track(row,tracks[2:]),("missing",None))
