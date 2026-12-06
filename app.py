"""SpotData: connect Spotify once, then read every stat about your listening."""
import base64
import hashlib
import json
import os
import re
import secrets
import threading
import time
from datetime import datetime

from flask import Flask, jsonify, redirect, request, send_from_directory, session

import importer
import stats
import store

ROOT = os.path.dirname(os.path.abspath(__file__))


def load_env(path=os.path.join(ROOT, ".env")):
    """Tiny .env reader so we do not pull python-dotenv."""
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip("'\""))


load_env()

CLIENT_ID = os.environ.get("SPOTIFY_CLIENT_ID", "")
CLIENT_SECRET = os.environ.get("SPOTIFY_CLIENT_SECRET", "")
REDIRECT_URI = os.environ.get("SPOTIFY_REDIRECT_URI", "http://127.0.0.1:8888/callback")
PORT = int(os.environ.get("PORT", "8888"))
HOST = os.environ.get("HOST", "127.0.0.1")
SYNC_MINUTES = int(os.environ.get("SYNC_MINUTES", "10"))
SCOPE = "user-read-recently-played user-top-read user-read-email"
AUTH = "https://accounts.spotify.com"
API = "https://api.spotify.com/v1"


def _secret_key():
    path = os.path.join(ROOT, ".session_key")
    if not os.path.exists(path):
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(secrets.token_hex(32))
    with open(path, encoding="utf-8") as fh:
        return fh.read().strip()


app = Flask(__name__, static_folder=os.path.join(ROOT, "static"), static_url_path="/static")
app.secret_key = _secret_key()
app.config["MAX_CONTENT_LENGTH"] = 1024 ** 3  # exports can be large


def b64(raw):
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def access_token(conn):
    """Return a valid access token, refreshing it if needed."""
    tokens = store.get_tokens(conn)
    if not tokens:
        return None
    if tokens["expires_at"] and tokens["expires_at"] - 60 > time.time():
        return tokens["access_token"]
    data = {"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"],
            "client_id": CLIENT_ID}
    if CLIENT_SECRET:
        data["client_secret"] = CLIENT_SECRET
    import requests
    res = requests.post(f"{AUTH}/api/token", data=data, timeout=20)
    if res.status_code != 200:
        store.clear_tokens(conn)
        return None
    body = res.json()
    store.set_tokens(conn, body["access_token"],
                     body.get("refresh_token", tokens["refresh_token"]),
                     int(time.time()) + body.get("expires_in", 3600),
                     body.get("scope"))
    return body["access_token"]


def api_get(conn, path, **params):
    import requests
    token = access_token(conn)
    if not token:
        return None
    res = requests.get(f"{API}/{path}", params=params,
                       headers={"Authorization": f"Bearer {token}"}, timeout=30)
    if res.status_code == 401:  # token revoked between calls
        store.clear_tokens(conn)
        return None
    res.raise_for_status()
    return res.json()


def recent_rows(items):
    """Map /me/player/recently-played items to play rows."""
    rows = []
    for item in items:
        track = item.get("track") or {}
        uri = track.get("uri")
        ts = item["played_at"].replace("T", " ").rstrip("Z").split(".")[0]
        ms = int(track.get("duration_ms") or 0)
        identity = uri or f"{track.get('name')}|{', '.join(a['name'] for a in track.get('artists', []))}"
        # Minute precision for dedupe: same track can't play twice in same minute
        ts_min = ts[:16]  # 'YYYY-MM-DD HH:MM'
        rows.append({
            "dedupe": f"{ts_min}|{identity}", "ts": ts, "ms_played": ms,
            "track": track.get("name"), "artist": ", ".join(
                a["name"] for a in track.get("artists", [])),
            "album": (track.get("album") or {}).get("name"), "track_uri": uri,
            "episode": None, "show": None, "episode_uri": None,
            "platform": None, "country": None, "reason_start": None,
            "reason_end": None, "shuffle": 0, "skipped": 0, "offline": 0,
            "incognito": 0, "source": "recent",
        })
    return rows


def collect_recent(conn):
    """Fetch the API's last 50 plays and store the new ones."""
    recent = api_get(conn, "me/player/recently-played", limit=50)
    if recent is None:
        return None
    rows = recent_rows(recent.get("items", []))
    return {"received": len(rows), "inserted": store.add_plays(conn, rows),
            "total": store.count_plays(conn)}


def poller(interval):
    """Keep collecting from now on; the API cannot give us anything older."""
    while True:
        try:
            conn = store.connect()
            if store.get_tokens(conn):
                result = collect_recent(conn)
                if result and result["inserted"]:
                    print(f"[sync] +{result['inserted']} plays", flush=True)
            conn.close()
        except Exception as exc:  # a dead network must not kill the poller
            print(f"[sync] failed: {exc}", flush=True)
        time.sleep(interval)


@app.get("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


@app.get("/login")
def login():
    verifier = secrets.token_urlsafe(64)
    session["verifier"] = verifier
    session["state"] = secrets.token_urlsafe(16)
    from urllib.parse import urlencode
    query = urlencode({
        "client_id": CLIENT_ID,
        "response_type": "code",
        "redirect_uri": REDIRECT_URI,
        "scope": SCOPE,
        "state": session["state"],
        "code_challenge_method": "S256",
        "code_challenge": b64(hashlib.sha256(verifier.encode()).digest()),
    })
    return redirect(f"{AUTH}/authorize?{query}")


@app.get("/callback")
def callback():
    from urllib.parse import quote
    err = request.args.get("error")
    if err:
        print(f"[login] spotify said: {err}", flush=True)
        return redirect("/?error=" + quote(err))
    if not request.args.get("code") or request.args.get("state") != session.get("state"):
        print("[login] state mismatch or missing code", flush=True)
        return redirect("/?error=" + quote("state mismatch (open /login again)"))
    import requests
    data = {"grant_type": "authorization_code", "code": request.args["code"],
            "redirect_uri": REDIRECT_URI, "client_id": CLIENT_ID,
            "code_verifier": session.pop("verifier", "")}
    if CLIENT_SECRET:
        data["client_secret"] = CLIENT_SECRET
    res = requests.post(f"{AUTH}/api/token", data=data, timeout=20)
    if res.status_code != 200:
        try:
            body = res.json()
            detail = body.get("error_description") or body.get("error")
        except ValueError:
            detail = res.text[:200]
        print(f"[login] token exchange {res.status_code}: {detail}", flush=True)
        return redirect("/?error=" + quote(f"token exchange: {detail}"))
    body = res.json()
    conn = store.connect()
    store.set_tokens(conn, body["access_token"], body.get("refresh_token"),
                     int(time.time()) + body.get("expires_in", 3600), body.get("scope"))
    conn.close()
    return redirect("/")


@app.post("/logout")
def logout():
    conn = store.connect()
    store.clear_tokens(conn)
    conn.close()
    return jsonify(ok=True)


@app.get("/api/status")
def status():
    conn = store.connect()
    tokens = store.get_tokens(conn)
    result = {"connected": bool(tokens), "client_id_set": bool(CLIENT_ID),
              "plays": store.count_plays(conn), "profile": None}
    if tokens:
        try:
            me = api_get(conn, "me")
            if me:
                result["profile"] = {"name": me.get("display_name"),
                                     "image": (me.get("images") or [{}])[0].get("url")
                                     if me.get("images") else None}
            else:
                result["connected"] = False
        except Exception:
            result["connected"] = False
    conn.close()
    return jsonify(result)


def _when(name):
    """Validated 'from'/'to' query param as a SQL timestamp, or None."""
    value = request.args.get(name, "").strip()
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    if ":" not in value:  # date only
        return dt.strftime("%Y-%m-%d") + (" 23:59:59" if name == "to" else " 00:00:00")
    if name == "to" and value.count(":") == 1:  # minute precision: include that minute
        return dt.strftime("%Y-%m-%d %H:%M:59")
    return dt.strftime("%Y-%m-%d %H:%M:%S")


@app.get("/api/stats")
def get_stats():
    date_from, date_to = _when("from"), _when("to")
    conn = store.connect()
    payload = stats.build(conn, date_from, date_to)
    conn.close()
    if payload.get("empty") and (date_from or date_to):
        payload["filtered"] = True
    return jsonify(payload)


@app.get("/api/plays")
def get_plays():
    offset = max(0, request.args.get("offset", 0, type=int))
    limit = min(200, max(1, request.args.get("limit", 50, type=int)))
    where, args = ["track IS NOT NULL"], []
    date_from, date_to = _when("from"), _when("to")
    if date_from:
        where.append("ts >= ?")
        args.append(date_from)
    if date_to:
        where.append("ts <= ?")
        args.append(date_to)
    conn = store.connect()
    rows = conn.execute(
        "SELECT ts, track, artist, track_uri FROM plays WHERE " + " AND ".join(where)
        + " ORDER BY ts DESC LIMIT ? OFFSET ?", args + [limit + 1, offset]).fetchall()
    conn.close()
    return jsonify(has_more=len(rows) > limit, items=[
        {"ts": r["ts"], "track": r["track"], "artist": r["artist"],
         "uri": r["track_uri"]} for r in rows[:limit]])


@app.get("/api/song")
def get_song():
    uri = request.args.get("uri", "")
    if not uri.startswith("spotify:track:"):
        return jsonify(error="not a Spotify track"), 400
    track_id = uri.split(":")[-1]
    if not re.fullmatch(r"[A-Za-z0-9]{22}", track_id):
        return jsonify(error="bad track id"), 400
    conn = store.connect()
    try:
        try:
            track = api_get(conn, f"tracks/{track_id}")
        except Exception:
            return jsonify(error="Spotify request failed"), 502
        if track is None:
            return jsonify(error="Connect Spotify to see song details"), 409
        artists = track.get("artists") or []
    finally:
        conn.close()
    album = track.get("album") or {}
    return jsonify({
        "name": track.get("name"),
        "artists": [a["name"] for a in artists],
        "album": album.get("name"),
        "image": (album.get("images") or [{}])[0].get("url"),
        "release_date": album.get("release_date"),
        "duration_ms": track.get("duration_ms"),
        "popularity": track.get("popularity"),
        "url": f"https://open.spotify.com/track/{track_id}",
    })


@app.post("/api/import")
def import_export():
    upload = request.files.get("file")
    if not upload:
        return jsonify(error="no file"), 400
    try:
        rows = importer.parse_upload(upload.filename, upload.read())
    except Exception as exc:  # bad zip / bad json
        return jsonify(error=f"could not read export: {exc}"), 400
    if not rows:
        return jsonify(error="no plays found in that file"), 400
    conn = store.connect()
    inserted = store.add_plays(conn, rows)
    total = store.count_plays(conn)
    conn.close()
    return jsonify(plays_found=len(rows), inserted=inserted,
                   duplicates=len(rows) - inserted, total=total)


@app.post("/api/sync")
def sync_recent():
    conn = store.connect()
    result = collect_recent(conn)
    conn.close()
    if result is None:
        return jsonify(error="not connected"), 401
    return jsonify(result)


@app.post("/api/enrich")
def enrich():
    conn = store.connect()
    artists, tracks = 0, 0
    for span in ("long_term", "medium_term", "short_term"):
        top = api_get(conn, "me/top/artists", limit=50, time_range=span)
        if not top:
            break
        for a in top.get("items", []):
            conn.execute(
                "INSERT INTO artist_meta (name, genres, popularity, followers) VALUES (?,?,?,?) "
                "ON CONFLICT(name) DO UPDATE SET genres=excluded.genres, "
                "popularity=excluded.popularity, followers=excluded.followers",
                (a.get("name"), json.dumps(a.get("genres") or []),
                 a.get("popularity"), (a.get("followers") or {}).get("total")))
            artists += 1
        top = api_get(conn, "me/top/tracks", limit=50, time_range=span)
        if not top:
            break
        for t in top.get("items", []):
            conn.execute(
                "INSERT INTO track_meta (uri, release_date, popularity, duration_ms) "
                "VALUES (?,?,?,?) ON CONFLICT(uri) DO UPDATE SET "
                "release_date=excluded.release_date, popularity=excluded.popularity, "
                "duration_ms=excluded.duration_ms",
                (t.get("uri"), (t.get("album") or {}).get("release_date"),
                 t.get("popularity"), t.get("duration_ms")))
            tracks += 1
    # Backfill metadata for every played track the top lists missed, so
    # release-year stats cover the whole history.
    missing = conn.execute("""
        SELECT DISTINCT p.track_uri FROM plays p
        LEFT JOIN track_meta m ON m.uri = p.track_uri
        WHERE p.track_uri LIKE 'spotify:track:%'
          AND (m.uri IS NULL OR m.release_date IS NULL)
        LIMIT 500
    """).fetchall()
    for (uri,) in missing:
        try:
            t = api_get(conn, f"tracks/{uri.split(':')[-1]}")
        except Exception:
            continue
        if not t:
            continue
        conn.execute(
            "INSERT INTO track_meta (uri, release_date, popularity, duration_ms) "
            "VALUES (?,?,?,?) ON CONFLICT(uri) DO UPDATE SET "
            "release_date=excluded.release_date, popularity=excluded.popularity, "
            "duration_ms=excluded.duration_ms",
            (t.get("uri"), (t.get("album") or {}).get("release_date"),
             t.get("popularity"), t.get("duration_ms")))
        tracks += 1
        time.sleep(0.05)
    remaining = conn.execute("""
        SELECT count(DISTINCT p.track_uri) FROM plays p
        LEFT JOIN track_meta m ON m.uri = p.track_uri
        WHERE p.track_uri LIKE 'spotify:track:%'
          AND (m.uri IS NULL OR m.release_date IS NULL)
    """).fetchone()[0]
    conn.commit()
    conn.close()
    return jsonify(artists=artists, tracks=tracks, remaining=remaining)


if __name__ == "__main__":
    threading.Thread(target=poller, args=(SYNC_MINUTES * 60,), daemon=True).start()
    app.run(host=HOST, port=PORT, debug=False)
