import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from pulsecrate.virtualdj import CueIndex, read_cues


class CueIndexTests(unittest.TestCase):
    def test_reuses_xml_and_prefers_exact_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "VirtualDJ").mkdir()
            db = root / "VirtualDJ" / "database.xml"
            first = root / "music" / "song.mp3"
            second = root / "other" / "song.mp3"
            db.write_text(f'<VirtualDJ_Database><Song FilePath="{second}"><Poi Num="1" Pos="2"/></Song><Song FilePath="{first}"><Poi Num="1" Pos="5"/></Song></VirtualDJ_Database>')
            index = CueIndex()
            import xml.etree.ElementTree as ET
            with patch("pulsecrate.virtualdj.ET.parse", wraps=ET.parse) as parse:
                self.assertEqual(index.read(first)[0]["position"], 5)
                self.assertEqual(index.read(second)[0]["position"], 2)
                self.assertEqual(index.read(first)[0]["position"], 5)
                self.assertEqual(parse.call_count, 1)
                db.write_text(f'<VirtualDJ_Database><Song FilePath="{first}"><Poi Num="1" Pos="123"/></Song></VirtualDJ_Database>')
                self.assertEqual(index.read(first)[0]["position"], 123)
                self.assertEqual(parse.call_count, 2)
            self.assertEqual(read_cues(first)[0]["position"], 123)
