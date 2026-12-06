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

While it is running, it polls the last 50 plays every `SYNC_MINUTES`
(default 10) and stores anything new — so history keeps growing on its own
from now on. It cannot backfill: if the app is off for long enough that you
play more than 50 tracks, that gap is lost.

## Run

```bash
make init          # copy .env.example -> .env (once)
make doctor        # checks interpreter, deps, .env, database
make install       # pip install -r requirements.txt
make run           # http://127.0.0.1:8888
```

`make` alone lists every target. The database is a single SQLite file
(`spotdata.db`). `PYTHON=` picks the interpreter (defaults to the first one
that already has Flask).

### Spotify app setup

In the [developer dashboard](https://developer.spotify.com/dashboard) create an
app and add the redirect URI **exactly** as in your `.env` (the default is
`http://127.0.0.1:8888/callback`):

```
http://127.0.0.1:8888/callback
```

Then put the client ID (and secret, optional — the login uses PKCE) in `.env`.
If you change the port, change `SPOTIFY_REDIRECT_URI` and `PORT` to match.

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
- The server binds to `127.0.0.1` only. This is a single-user local app.
- Auto-sync and the **Sync recent** button use the same code path; both are
  idempotent thanks to the dedupe key.

## Tests

```bash
make test
```
