"""Parse Spotify data exports (Extended Streaming History and the older format)."""
import json
import zipfile
from datetime import datetime, timezone


def _ts_extended(value):
    # '2021-05-10T07:43:13Z'
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _ts_legacy(value):
    # '2020-03-01 08:12' -- local time from the old export, kept as-is.
    dt = datetime.fromisoformat(value)
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def normalize(item):
    """Turn one raw export entry into a row dict, or None if it is not a play."""
    if not isinstance(item, dict):
        return None

    if "ts" in item:  # Extended Streaming History
        try:
            ts = _ts_extended(item["ts"])
        except (TypeError, ValueError):
            return None
        track = item.get("master_metadata_track_name")
        artist = item.get("master_metadata_album_artist_name")
        album = item.get("master_metadata_album_album_name")
        uri = item.get("spotify_track_uri")
        episode = item.get("episode_name")
        if not (track or episode):
            return None
    elif "endTime" in item:  # Legacy StreamingHistory*.json
        try:
            ts = _ts_legacy(item["endTime"])
        except (TypeError, ValueError):
            return None
        track = item.get("trackName")
        artist = item.get("artistName")
        album = None
        uri = None
        episode = None
        if not track:
            return None
    else:
        return None

    ms = int(item.get("ms_played") or item.get("msPlayed") or 0)
    shuffle = item.get("shuffle")
    row = {
        "ts": ts,
        "ms_played": ms,
        "track": track,
        "artist": artist,
        "album": album,
        "track_uri": uri,
        "episode": episode,
        "show": item.get("episode_show_name"),
        "episode_uri": item.get("spotify_episode_uri"),
        "platform": item.get("platform"),
        "country": item.get("conn_country"),
        "reason_start": item.get("reason_start"),
        "reason_end": item.get("reason_end"),
        "shuffle": 1 if shuffle else 0,
        "skipped": 1 if item.get("skipped") else 0,
        "offline": 1 if item.get("offline") else 0,
        "incognito": 1 if item.get("incognito_mode") else 0,
        "source": "export",
    }
    # Identity for dedupe: track_uri if available, else track|artist (no ms_played)
    # Minute precision: same track can't play twice in same minute
    ts_min = ts[:16]  # 'YYYY-MM-DD HH:MM'
    identity = uri or f"{track}|{artist}"
    row["dedupe"] = f"{ts_min}|{identity}"
    return row


def _items(obj):
    """Yield play-shaped dicts from a parsed JSON file of any export shape."""
    if isinstance(obj, list):
        yield from obj
    elif isinstance(obj, dict):
        for value in obj.values():
            if isinstance(value, list):
                yield from value


def parse_file(name, raw):
    try:
        obj = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return []
    rows = []
    for item in _items(obj):
        row = normalize(item)
        if row:
            rows.append(row)
    return rows


def parse_upload(filename, data):
    """Parse an uploaded .zip (the real export) or a single .json file."""
    if filename.lower().endswith(".zip"):
        rows = []
        with zipfile.ZipFile(__import__("io").BytesIO(data)) as zf:
            for member in zf.namelist():
                if not member.lower().endswith(".json"):
                    continue
                rows.extend(parse_file(member, zf.read(member)))
        return rows
    return parse_file(filename, data)
