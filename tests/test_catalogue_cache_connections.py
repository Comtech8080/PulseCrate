import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pulsecrate.genre_detection import MusicBrainzGenreDetector


class CatalogueCacheConnectionsTest(unittest.TestCase):
    def test_cache_closes_connections_without_gc(self):
        connections = []
        original_connect = sqlite3.connect

        def tracked_connect(*args, **kwargs):
            connection = original_connect(*args, **kwargs)
            connections.append(connection)
            return connection

        with tempfile.TemporaryDirectory() as tmp:
            detector = MusicBrainzGenreDetector()
            with patch("pulsecrate.genre_detection.sqlite3.connect", side_effect=tracked_connect):
                detector.set_cache_path(Path(tmp) / "cache.sqlite3")
                for index in range(1100):
                    url = "https://example.invalid/" + str(index)
                    detector._disk_cache(url, {"index": index})
                    self.assertEqual(detector._disk_cache(url), {"index": index})
                for connection in connections:
                    with self.assertRaises(sqlite3.ProgrammingError):
                        connection.execute("SELECT 1")

    def test_cache_closes_connection_on_serialization_error(self):
        connections = []
        original_connect = sqlite3.connect

        def tracked_connect(*args, **kwargs):
            connection = original_connect(*args, **kwargs)
            connections.append(connection)
            return connection

        with tempfile.TemporaryDirectory() as tmp:
            detector = MusicBrainzGenreDetector()
            detector.set_cache_path(Path(tmp) / "cache.sqlite3")
            with patch("pulsecrate.genre_detection.sqlite3.connect", side_effect=tracked_connect):
                with self.assertRaises(TypeError):
                    detector._disk_cache("https://example.invalid/", object())
            self.assertEqual(len(connections), 1)
            with self.assertRaises(sqlite3.ProgrammingError):
                connections[0].execute("SELECT 1")
