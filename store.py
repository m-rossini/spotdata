"""SQLite storage: one table of plays, plus metadata caches."""
import os
import sqlite3

ROOT = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("SPOTDATA_DB", os.path.join(ROOT, "spotdata.db"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS plays (
  dedupe TEXT PRIMARY KEY,
  ts TEXT NOT NULL,              -- 'YYYY-MM-DD HH:MM:SS' (UTC for exports)
  ms_played INTEGER NOT NULL DEFAULT 0,
  track TEXT, artist TEXT, album TEXT, track_uri TEXT,
  episode TEXT, show TEXT, episode_uri TEXT,
  platform TEXT, country TEXT,
  reason_start TEXT, reason_end TEXT,
  shuffle INTEGER NOT NULL DEFAULT 0,
  skipped INTEGER NOT NULL DEFAULT 0,
  offline INTEGER NOT NULL DEFAULT 0,
  incognito INTEGER NOT NULL DEFAULT 0,
  source TEXT NOT NULL           -- 'export' | 'recent'
);
CREATE INDEX IF NOT EXISTS plays_ts ON plays(ts);
CREATE INDEX IF NOT EXISTS plays_artist ON plays(artist);
CREATE INDEX IF NOT EXISTS plays_track ON plays(track_uri);

CREATE TABLE IF NOT EXISTS track_meta (
  uri TEXT PRIMARY KEY, release_date TEXT, popularity INTEGER, duration_ms INTEGER
);
CREATE TABLE IF NOT EXISTS artist_meta (
  name TEXT PRIMARY KEY, genres TEXT, popularity INTEGER, followers INTEGER
);
CREATE TABLE IF NOT EXISTS tokens (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  access_token TEXT, refresh_token TEXT, expires_at INTEGER, scope TEXT
);
"""

COLS = ("dedupe", "ts", "ms_played", "track", "artist", "album", "track_uri",
        "episode", "show", "episode_uri", "platform", "country",
        "reason_start", "reason_end", "shuffle", "skipped", "offline",
        "incognito", "source")

INSERT = f"INSERT OR IGNORE INTO plays ({','.join(COLS)}) VALUES ({','.join('?' * len(COLS))})"


def connect():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    try:
        # Same play from different sources can carry a different ms_played
        # (API duration vs export), so dedupe on timestamp + song identity.
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS plays_once ON plays("
                     "ts, coalesce(track_uri, track || '|' || artist))")
    except sqlite3.IntegrityError:
        pass  # pre-existing duplicates: the dedupe primary key still applies
    return conn


def add_plays(conn, plays):
    """Insert normalized plays; returns (inserted, ignored)."""
    before = conn.total_changes
    conn.executemany(INSERT, [tuple(p[c] for c in COLS) for p in plays])
    conn.commit()
    return conn.total_changes - before


def count_plays(conn):
    return conn.execute("SELECT count(*) FROM plays").fetchone()[0]


def get_tokens(conn):
    row = conn.execute("SELECT * FROM tokens WHERE id = 1").fetchone()
    return dict(row) if row else None


def set_tokens(conn, access, refresh, expires_at, scope=None):
    conn.execute(
        "INSERT INTO tokens (id, access_token, refresh_token, expires_at, scope) "
        "VALUES (1, ?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET "
        "access_token=excluded.access_token, refresh_token=excluded.refresh_token, "
        "expires_at=excluded.expires_at, scope=excluded.scope",
        (access, refresh, expires_at, scope),
    )
    conn.commit()


def clear_tokens(conn):
    conn.execute("DELETE FROM tokens")
    conn.commit()
