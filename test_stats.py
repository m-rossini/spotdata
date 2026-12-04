import os
import tempfile
import unittest

os.environ["SPOTDATA_DB"] = os.path.join(tempfile.mkdtemp(), "test.db")

import importer  # noqa: E402
import stats  # noqa: E402
import store  # noqa: E402

from app import recent_rows  # noqa: E402


EXTENDED = {
    "ts": "2021-05-10T07:43:13Z", "ms_played": 256000,
    "master_metadata_track_name": "Song A",
    "master_metadata_album_artist_name": "Artist A",
    "master_metadata_album_album_name": "Album A",
    "spotify_track_uri": "spotify:track:a", "skipped": False,
    "reason_end": "trackdone", "platform": "Android",
}
LEGACY = {"endTime": "2021-05-10 08:00", "msPlayed": 120000,
          "trackName": "Song B", "artistName": "Artist B"}


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.conn = store.connect()
        self.conn.execute("DELETE FROM plays")
        self.conn.commit()

    def tearDown(self):
        self.conn.close()

    def test_normalize_both_formats(self):
        self.assertEqual(importer.normalize(EXTENDED)["ts"], "2021-05-10 07:43:13")
        self.assertEqual(importer.normalize(LEGACY)["artist"], "Artist B")
        self.assertIsNone(importer.normalize({"unrelated": 1}))

    def test_dedupe(self):
        rows = [importer.normalize(EXTENDED), importer.normalize(LEGACY)]
        self.assertEqual(store.add_plays(self.conn, rows), 2)
        self.assertEqual(store.add_plays(self.conn, rows), 0)
        self.assertEqual(store.count_plays(self.conn), 2)

    def test_stats_smile(self):
        rows = [importer.normalize(EXTENDED), importer.normalize(LEGACY)]
        store.add_plays(self.conn, rows)
        data = stats.build(self.conn)
        self.assertFalse(data["empty"])
        kpis = data["sections"][0]["items"]
        self.assertEqual(kpis[0]["value"], 2)
        self.assertAlmostEqual(kpis[1]["value"], (256000 + 120000) / 3_600_000)


class RecentTest(unittest.TestCase):
    def test_recent_rows(self):
        items = [{
            "played_at": "2024-01-02T03:04:05.678Z",
            "track": {"uri": "spotify:track:x", "name": "T", "duration_ms": 180000,
                      "artists": [{"name": "A"}], "album": {"name": "Al"}},
        }]
        row = recent_rows(items)[0]
        self.assertEqual(row["ts"], "2024-01-02 03:04:05")
        self.assertEqual(row["dedupe"], "2024-01-02 03:04:05|spotify:track:x|180000")
        self.assertEqual(row["artist"], "A")
        self.assertEqual(row["source"], "recent")


if __name__ == "__main__":
    unittest.main()
