# SpotData

Your own Spotify listening statistics. Connect once, then look at your whole
listening life: top tracks, artists and albums, hours per month, when you
listen, skips, streaks, discoveries, genres, decades and more.

## Two data sources (read this first)

The Spotify Web API **does not expose your lifetime history**. It only gives:

- the last 50 plays (`/me/player/recently-played`), and
- your top 50 items over three time ranges (`/me/top/*`).

For real lifetime numbers you need Spotify's **Extended streaming history**:

1. <https://www.spotify.com/account/privacy/> → *Download your data* →
   tick **Extended streaming history**.
2. Wait for the email (usually a few days), download the ZIP.
3. Import that ZIP in SpotData. Nothing leaves your machine.

The app does both: OAuth for live data, import for full history.

A separate updater process polls the last 50 plays every `SYNC_MINUTES`
(default 10) and stores anything new, so history keeps growing on its own
even when the browser is closed or the web server is stopped. It cannot
backfill: if the updater is off long enough that you play more than 50
tracks, that gap is lost.

## Run

```bash
make init          # copy .env.example -> .env (once)
make doctor        # checks interpreter, deps, .env, database
make install       # pip install -r requirements.txt
make run           # web app on http://127.0.0.1:8890
make sync          # updater, in a second terminal
```

`make` alone lists every target. The database is a single SQLite file shared by
both processes. It lives at `SPOTDATA_DB` (default `spotdata.db` next to
`app.py`; the Makefile defaults it to `../data/spotify/marcos/spotdata.db`).
SQLite runs in WAL mode with a busy timeout so the web app and updater can
read/write it at the same time. `PYTHON=` picks the interpreter (defaults to
the first one that already has Flask).

### Containers

Containers run through Compose, detached:

```bash
make up      # build and start web + updater in the background
make logs    # follow their output (Ctrl-C stops following, not the containers)
make down    # stop and remove both containers
```

The web app is on `:PORT`, taken from the workspace port registry
(`SPOTDATA_PORT_WEB`, currently 8890). Both services mount the database's directory at
`/data` (not just the DB file) so SQLite can share its WAL/SHM files.
Stopping or restarting the web container does not stop the updater or
syncing.

### Deploy to another machine

```bash
make deploy TARGET=user@machine
```

This copies the app, `.env` and a consistent snapshot of the local SQLite
database to `~/spotdata` on the target (`REMOTE_DIR=spotdata` to change it),
backs up any previous remote database to `spotdata.db.bak`, then rebuilds and
restarts the web and updater containers there. The target needs SSH access and
Docker or Podman with Compose. The app listens on the same `PORT` (default
8890): `http://machine:8890/`.

### Spotify app setup

In the [developer dashboard](https://developer.spotify.com/dashboard) create an
app and add the redirect URI **exactly** as in your `.env` (the default is
`http://127.0.0.1:8890/callback`):

```
http://127.0.0.1:8890/callback
```

Then put the client ID (and secret, optional — the login uses PKCE) in `.env`.
If you change the port, change `SPOTIFY_REDIRECT_URI` and `PORT` to match.

## In the browser

Open `http://[IP_ADDRESS]:8890/` (or your `PORT`). The page shows KPIs at the top, then one card per stat: rankings, time-of-day heatmaps, streaks, genres-decades taste, behaviours and milestones.

- **Date range:** use **From** / **To** to filter every stat to a window. The URL reflects the filter, so you can bookmark or share a range.
- **Import history:** drag your Spotify Extended streaming-history `.zip` onto the drop zone, or click to choose it. Exact duplicates are dropped, so re-importing is safe. The legacy `StreamingHistory*.json` also works.
- **Sync recent:** **Sync recent** polls Spotify's last 50 plays and stores anything new. It's the same code path the standalone `make sync` updater uses, so both stay in sync.
- **Enrich metadata:** **Enrich metadata** fetches release years and popularity for played tracks so release-year stats cover your full history. Click again if it reports tracks left.
- **Cards:** every stat card is draggable — grab the `⋮⋮` grip to reorder them. Your order is remembered for the session.
- **Song detail:** click a track in the recent-plays list to see its album, release date, popularity and total plays.

## What you get

| Area | Stats |
|---|---|
| Totals | plays, hours, unique tracks/artists/albums, active days, plays per day, average track length, skip rate |
| Rankings | top tracks, artists, albums, most played by time |
| Time | hours per month, hour × weekday heatmap, plays by hour, longest daily streak, longest session, heaviest day |
| Taste | new artists per year, release years, top-artist share, play length |
| Behaviours | shuffle / offline / incognito share, how tracks end, longest on-repeat run, most played track in one day |
| Milestones | first and last play, average release year and release-to-play lag, binge records |

Release years use **Enrich metadata**, which fetches metadata for every played
track (a few calls per 50 tracks; click again if it reports tracks left).
Spotify no longer returns artist genres, so that stat stays empty.

## Adding a stat

Every stat is a SQL query in `stats.py`. Add a `bars(...)` call (or a `line` /
`facts` section) to the list in `build()`; the UI renders it automatically.

## Notes and limits

- Plays imported from the API use the track duration as listening time, because
  the API does not report how long you actually listened.
- The legacy export (`StreamingHistory*.json`) only has local timestamps and no
  URIs; those are stored as-is and counted.
- Exact duplicate rows are dropped on re-import, so importing twice is safe.
- Run directly, the server binds to `127.0.0.1` only; the container image binds
  `0.0.0.0` so the deployed app is reachable on the LAN.
- The updater and the **Sync recent** button use the same code path; both are
  idempotent thanks to the dedupe key. The web app never polls on its own.

## Tests

```bash
make test
```
