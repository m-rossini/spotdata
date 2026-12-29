import os
import tempfile
import time
import unittest
from unittest.mock import patch

os.environ["SPOTDATA_DB"] = os.path.join(tempfile.mkdtemp(), "test.db")

import importer  # noqa: E402
import stats  # noqa: E402
import store  # noqa: E402
import sync  # noqa: E402

from app import app as flask_app, recent_rows  # noqa: E402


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

    def test_dedupe_ignores_ms(self):
        first = importer.normalize(EXTENDED)
        second = importer.normalize({**EXTENDED, "ms_played": 1000})  # same play, other source
        self.assertEqual(store.add_plays(self.conn, [first]), 1)
        self.assertEqual(store.add_plays(self.conn, [second]), 0)
        later = importer.normalize({**EXTENDED, "ts": "2021-05-10T09:00:00Z"})
        self.assertEqual(store.add_plays(self.conn, [later]), 1)
        self.assertEqual(store.count_plays(self.conn), 2)

    def test_metadata_stats(self):
        store.add_plays(self.conn, [importer.normalize(EXTENDED)])
        self.conn.execute("INSERT INTO track_meta (uri, release_date) VALUES (?,?)",
                          ("spotify:track:a", "1988-05-01"))
        self.conn.commit()
        data = stats.build(self.conn)
        years = next(s for s in data["sections"] if s.get("title") == "Release years")
        self.assertEqual(years["items"][0]["label"], "1988")
        labels = {i["label"]: i["value"] for i in data["sections"][0]["items"]}
        self.assertEqual(labels["Avg release year"], "1988")
        self.assertEqual(labels["Avg release-to-play lag"], "33 years")
        self.assertFalse(any(s["type"] == "facts" for s in data["sections"]))
        self.assertTrue(any(s.get("title") == "Play length" for s in data["sections"]))

    def test_stats_smile(self):
        rows = [importer.normalize(EXTENDED), importer.normalize(LEGACY)]
        store.add_plays(self.conn, rows)
        data = stats.build(self.conn)
        self.assertFalse(data["empty"])
        kpis = data["sections"][0]["items"]
        self.assertEqual(kpis[0]["value"], 2)
        self.assertAlmostEqual(kpis[1]["value"], (256000 + 120000) / 3_600_000)
        by_label = {i["label"]: i for i in kpis}
        for label in ("Listening / active day", "Longest streak (days)",
                      "Avg play length", "Countries", "Platforms"):
            self.assertIn(label, by_label)
        self.assertEqual(by_label["Longest streak (days)"]["value"], 1)
        self.assertAlmostEqual(by_label["Listening / active day"]["value"],
                               (256000 + 120000) / 3_600_000)
        session = next(i for i in kpis if i["label"] == "Longest session")
        self.assertEqual(session["fmt"], "min")
        tracks = next(s for s in data["sections"] if s["type"] == "tracks")
        self.assertEqual([t["track"] for t in tracks["items"]], ["Song B", "Song A"])
        self.assertEqual(tracks["items"][0]["plays"], 1)
        top = next(s for s in data["sections"] if s.get("title") == "Top tracks")
        self.assertEqual(top["kind"], "track")
        self.assertIn("spotify:track:a", [t["uri"] for t in top["items"]])
        line = next(s for s in data["sections"] if s["type"] == "line")
        self.assertEqual(set(line["buckets"]), {"day", "week", "month"})

    def test_plays_paging(self):
        newer = importer.normalize({**EXTENDED, "ts": "2021-05-10T09:00:00Z",
                                    "spotify_track_uri": "spotify:track:b",
                                    "master_metadata_track_name": "Song B"})
        store.add_plays(self.conn, [importer.normalize(EXTENDED), newer])
        client = flask_app.test_client()
        first = client.get("/api/plays?limit=1").get_json()
        self.assertEqual([t["track"] for t in first["items"]], ["Song B"])
        self.assertEqual(first["items"][0]["plays"], 1)
        self.assertTrue(first["has_more"])
        second = client.get("/api/plays?offset=1&limit=1").get_json()
        self.assertEqual([t["track"] for t in second["items"]], ["Song A"])
        self.assertFalse(second["has_more"])

    def test_range_filter(self):
        rows = [importer.normalize(EXTENDED),
                importer.normalize({**EXTENDED, "ts": "2021-05-11T00:00:00Z",
                                    "spotify_track_uri": "spotify:track:c"})]
        store.add_plays(self.conn, rows)
        day = stats.build(self.conn, "2021-05-10 00:00:00", "2021-05-10 23:59:59")
        self.assertEqual(day["status"]["plays"], 1)
        self.assertEqual(stats.build(self.conn)["status"]["plays"], 2)  # temp table dropped
        client = flask_app.test_client()
        j = client.get("/api/stats?from=2021-05-10&to=2021-05-10").get_json()
        self.assertEqual(j["status"]["plays"], 1)
        minute = client.get("/api/stats?from=2021-05-10T07:43&to=2021-05-10T07:43").get_json()
        self.assertEqual(minute["status"]["plays"], 1)
        p = client.get("/api/plays?from=2021-05-11&to=2021-05-11").get_json()
        self.assertEqual([t["track"] for t in p["items"]], ["Song A"])


class SyncTest(unittest.TestCase):
    def setUp(self):
        self.conn = store.connect()
        self.conn.execute("DELETE FROM plays")
        self.conn.execute("DELETE FROM tokens")
        self.conn.commit()

    def tearDown(self):
        self.conn.close()

    def test_wal_enabled(self):
        mode = self.conn.execute("PRAGMA journal_mode").fetchone()[0]
        self.assertEqual(mode.lower(), "wal")

    def test_sync_once(self):
        self.assertIsNone(sync.sync_once())  # not connected
        store.set_tokens(self.conn, "access", "refresh", int(time.time()) + 3600)
        items = [{
            "played_at": "2024-01-02T03:04:05.678Z",
            "track": {"uri": "spotify:track:x", "name": "T", "duration_ms": 180000,
                      "artists": [{"name": "A"}], "album": {"name": "Al"}},
        }]
        with patch.object(sync.app, "api_get", return_value={"items": items}):
            result = sync.sync_once()
        self.assertEqual(result["inserted"], 1)
        self.assertEqual(store.count_plays(self.conn), 1)


class RecentTest(unittest.TestCase):
    def test_recent_rows(self):
        items = [{
            "played_at": "2024-01-02T03:04:05.678Z",
            "track": {"uri": "spotify:track:x", "name": "T", "duration_ms": 180000,
                      "artists": [{"name": "A"}], "album": {"name": "Al"}},
        }]
        row = recent_rows(items)[0]
        self.assertEqual(row["ts"], "2024-01-02 03:04:05")
        self.assertEqual(row["dedupe"], "2024-01-02 03:04|spotify:track:x")
        self.assertEqual(row["artist"], "A")
        self.assertEqual(row["source"], "recent")


if __name__ == "__main__":
    unittest.main()
