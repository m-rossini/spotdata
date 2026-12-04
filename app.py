"""SpotData: connect Spotify once, then read every stat about your listening."""
import base64
import hashlib
import json
import os
import secrets
import threading
import time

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


app = Flask(__name__, static_folder=os.path.join(ROOT, "static"), static_url_path="")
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
        rows.append({
            "dedupe": f"{ts}|{uri}|{ms}", "ts": ts, "ms_played": ms,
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


@app.get("/api/stats")
def get_stats():
    conn = store.connect()
    payload = stats.build(conn)
    conn.close()
    return jsonify(payload)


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
    conn.commit()
    conn.close()
    return jsonify(artists=artists, tracks=tracks)


if __name__ == "__main__":
    threading.Thread(target=poller, args=(SYNC_MINUTES * 60,), daemon=True).start()
    app.run(host="127.0.0.1", port=PORT, debug=False)
