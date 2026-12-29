"""All derived statistics. Every section is plain SQL over the plays table."""
from collections import Counter

DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def build(conn, date_from=None, date_to=None):
    """Whole-table stats, or only plays in date_from..date_to (inclusive)."""
    where, args = [], []
    if date_from:
        where.append("ts >= ?")
        args.append(date_from)
    if date_to:
        where.append("ts <= ?")
        args.append(date_to)
    if not where:
        return _build(conn)
    # A temp table shadows main.plays for every query inside _build().
    conn.execute("CREATE TEMP TABLE plays AS SELECT * FROM main.plays WHERE "
                 + " AND ".join(where), args)
    try:
        return _build(conn)
    finally:
        conn.execute("DROP TABLE temp.plays")


def _build(conn):
    q = lambda sql, args=(): conn.execute(sql, args).fetchall()

    total = q("""
        SELECT count(*) n, coalesce(sum(ms_played),0) ms,
               count(DISTINCT coalesce(track_uri, track || '|' || artist)) tracks,
               count(DISTINCT artist) artists,
               count(DISTINCT album) albums,
               count(DISTINCT substr(ts,1,10)) days
        FROM plays WHERE track IS NOT NULL OR episode IS NOT NULL
    """)[0]
    if not total["n"]:
        return {"empty": True, "sections": []}

    n, ms = total["n"], total["ms"]
    skips = q("SELECT coalesce(sum(skipped),0) s FROM plays WHERE track IS NOT NULL")[0]["s"]
    countries = q("SELECT count(DISTINCT country) c FROM plays WHERE country IS NOT NULL AND country != ''")[0]["c"]
    platforms = q("SELECT count(DISTINCT platform) p FROM plays WHERE platform IS NOT NULL AND platform != ''")[0]["p"]
    hours = ms / 3_600_000
    per_day = n / total["days"] if total["days"] else 0
    hours_per_day = hours / total["days"] if total["days"] else 0
    avg_min = ms / n / 60_000

    # Longest streak of consecutive active days.
    streak = q("""
        WITH d AS (SELECT DISTINCT date(ts) AS day FROM plays),
        g AS (SELECT day, julianday(day) - row_number() OVER (ORDER BY day) AS grp FROM d)
        SELECT count(*) AS n, min(day) AS start, max(day) AS end
        FROM g GROUP BY grp ORDER BY n DESC LIMIT 1
    """)
    streak = streak[0] if streak else None

    kpis = [
        {"label": "Plays", "value": n, "fmt": "int"},
        {"label": "Listening time", "value": hours, "fmt": "hours",
         "note": f"≈ {hours / 24:,.0f} days" if hours >= 24 else None},
        {"label": "Unique tracks", "value": total["tracks"], "fmt": "int"},
        {"label": "Artists", "value": total["artists"], "fmt": "int"},
        {"label": "Albums", "value": total["albums"], "fmt": "int"},
        {"label": "Active days", "value": total["days"], "fmt": "int"},
        {"label": "Listening / active day", "value": hours_per_day, "fmt": "hours"},
        {"label": "Longest streak (days)", "value": streak["n"] if streak else 0, "fmt": "int"},
        {"label": "Plays / active day", "value": per_day, "fmt": "dec"},
        {"label": "Avg play length", "value": avg_min, "fmt": "min"},
        {"label": "Skip rate", "value": 100 * skips / n, "fmt": "pct"},
        {"label": "Countries", "value": countries, "fmt": "int"},
        {"label": "Platforms", "value": platforms, "fmt": "int"},
    ]
    sections = [{"type": "kpis", "items": kpis}]

    def bars(title, sql, fmt="int", limit=None, kind=None, unit="plays"):
        rows = q(sql)
        return {"type": "bars", "title": title, "fmt": fmt, "kind": kind,
                "unit": unit, "items": [
            {"label": r["label"], "sub": r["sub"] if "sub" in r.keys() else None,
             "uri": r["uri"] if "uri" in r.keys() else None,
             "value": r["value"]} for r in rows
        ]}

    sections.append(bars("Top tracks", """
        SELECT track AS label, max(artist) AS sub, max(track_uri) AS uri, count(*) AS value
        FROM plays WHERE track IS NOT NULL
        GROUP BY coalesce(track_uri, track || '|' || artist)
        ORDER BY value DESC LIMIT 15
    """, kind="track"))
    sections.append(bars("Top artists", """
        SELECT artist AS label, NULL AS sub, count(*) AS value
        FROM plays WHERE artist IS NOT NULL
        GROUP BY artist ORDER BY value DESC LIMIT 15
    """, kind="artist"))
    sections.append(bars("Top albums", """
        SELECT album AS label, max(artist) AS sub, count(*) AS value
        FROM plays WHERE album IS NOT NULL
        GROUP BY album ORDER BY value DESC LIMIT 15
    """, kind="album"))
    sections.append(bars("Most played by time", """
        SELECT track AS label, max(artist) AS sub, max(track_uri) AS uri,
               sum(ms_played) / 60000 AS value
        FROM plays WHERE track IS NOT NULL
        GROUP BY coalesce(track_uri, track || '|' || artist)
        ORDER BY value DESC LIMIT 15
    """, fmt="min", kind="track", unit=None))

    sections.append(bars("Play length", """
        SELECT CASE
            WHEN ms_played < 120000 THEN '< 2 min'
            WHEN ms_played < 180000 THEN '2-3 min'
            WHEN ms_played < 240000 THEN '3-4 min'
            WHEN ms_played < 300000 THEN '4-5 min'
            WHEN ms_played < 420000 THEN '5-7 min'
            ELSE '7 min +' END AS label,
          NULL AS sub, count(*) AS value
        FROM plays WHERE track IS NOT NULL
        GROUP BY label ORDER BY value DESC
    """))

    years = q("""
        SELECT substr(m.release_date,1,4) AS label, NULL AS sub, count(*) AS value
        FROM plays p JOIN track_meta m ON m.uri = p.track_uri
        WHERE m.release_date GLOB '[0-9][0-9][0-9][0-9]*'
        GROUP BY label ORDER BY value DESC
    """)
    if years:
        sections.append({"type": "bars", "title": "Release years", "fmt": "int",
                         "kind": None, "unit": "plays", "items": [
                             {"label": r["label"], "sub": None, "uri": None,
                              "value": r["value"]} for r in years]})

    # Listening hours, bucketed by day, ISO week or month.
    buckets = {}
    for name, expr in (("day", "substr(ts,1,10)"),
                       ("week", "strftime('%Y-W%W', ts)"),
                       ("month", "substr(ts,1,7)")):
        rows = q(f"""
            SELECT {expr} AS b, sum(ms_played) / 3600000.0 AS h
            FROM plays WHERE track IS NOT NULL OR episode IS NOT NULL
            GROUP BY b ORDER BY b
        """)
        buckets[name] = {"labels": [r["b"] for r in rows],
                         "data": [round(r["h"], 1) for r in rows]}
    sections.append({"type": "line", "title": "Listening hours", "unit": "hours", "buckets": buckets})

    # Hour x weekday heatmap.
    heat = [[0] * 24 for _ in range(7)]
    for r in q("""
        SELECT cast(strftime('%w', ts) AS int) AS wd,
               cast(substr(ts,12,2) AS int) AS h, count(*) AS n
        FROM plays WHERE track IS NOT NULL GROUP BY wd, h
    """):
        heat[(r["wd"] + 6) % 7][r["h"]] = r["n"]  # Sunday(0) -> Monday-first
    sections.append({"type": "heatmap", "title": "When you listen", "unit": "plays",
                     "rows": DAY_NAMES, "cols": list(range(24)), "values": heat})

    sections.append(bars("Plays by hour of day", """
        SELECT printf('%02d h', cast(substr(ts,12,2) AS int)) AS label, NULL AS sub, count(*) AS value
        FROM plays WHERE track IS NOT NULL GROUP BY label ORDER BY min(substr(ts,12,2))
    """))

    sections.append(bars("Platforms", """
        SELECT coalesce(platform,'unknown') AS label, NULL AS sub, count(*) AS value
        FROM plays GROUP BY label ORDER BY value DESC LIMIT 10
    """))
    sections.append(bars("Countries", """
        SELECT coalesce(country,'unknown') AS label, NULL AS sub, count(*) AS value
        FROM plays GROUP BY label ORDER BY value DESC LIMIT 10
    """, kind="country"))
    sections.append(bars("How tracks end", """
        SELECT coalesce(reason_end,'unknown') AS label, NULL AS sub, count(*) AS value
        FROM plays WHERE track IS NOT NULL GROUP BY label ORDER BY value DESC LIMIT 10
    """))

    discover = q("""
        SELECT y AS label, NULL AS sub, count(*) AS value FROM (
            SELECT artist, min(substr(ts,1,4)) AS y FROM plays
            WHERE artist IS NOT NULL GROUP BY artist
        ) GROUP BY y ORDER BY y
    """)
    sections.append({"type": "bars", "title": "New artists discovered per year",
                     "fmt": "int", "unit": "artists",
                     "items": [{"label": r["label"], "sub": None, "value": r["value"]}
                               for r in discover]})

    # Longest continuous session (gap under 30 minutes).
    session = q("""
        WITH p AS (
            SELECT ts, ms_played,
                   (julianday(ts) - julianday(LAG(ts) OVER (ORDER BY ts))) * 1440 AS gap
            FROM plays WHERE track IS NOT NULL
        ), s AS (
            SELECT ts, ms_played,
                   sum(CASE WHEN gap IS NULL OR gap > 30 THEN 1 ELSE 0 END)
                   OVER (ORDER BY ts ROWS UNBOUNDED PRECEDING) AS sid
            FROM p
        ) SELECT max(total) AS m FROM (
            SELECT sid, sum(ms_played) / 60000.0 AS total FROM s GROUP BY sid
        )
    """)
    session = session[0]["m"] if session else None

    binge = q("""
        SELECT track AS label, artist AS sub, count(*) AS value
        FROM plays WHERE track IS NOT NULL
        GROUP BY coalesce(track_uri, track || '|' || artist), date(ts)
        ORDER BY value DESC LIMIT 1
    """)
    binge = binge[0] if binge else None

    repeat = q("""
        WITH p AS (
            SELECT ts, track, artist,
                   coalesce(track_uri, track || '|' || artist) AS k,
                   LAG(coalesce(track_uri, track || '|' || artist))
                   OVER (ORDER BY ts) AS pk
            FROM plays WHERE track IS NOT NULL
        ), g AS (
            SELECT ts, track, artist, k,
                   sum(CASE WHEN k IS NOT pk THEN 1 ELSE 0 END)
                   OVER (ORDER BY ts) AS grp
            FROM p
        )
        SELECT max(track) AS label, max(artist) AS sub, count(*) AS value
        FROM g GROUP BY grp ORDER BY value DESC LIMIT 1
    """)

    best_day = q("""
        SELECT date(ts) AS d, sum(ms_played) / 60000.0 AS mins
        FROM plays WHERE track IS NOT NULL GROUP BY d ORDER BY mins DESC LIMIT 1
    """)

    edges = q("SELECT min(ts) AS first, max(ts) AS last FROM plays")[0]
    shares = q("""
        SELECT sum(shuffle) sh, sum(offline) off, sum(incognito) inc
        FROM plays WHERE track IS NOT NULL
    """)[0]
    top_artist = q("""
        SELECT artist, count(*) n FROM plays WHERE artist IS NOT NULL
        GROUP BY artist ORDER BY n DESC LIMIT 1
    """)
    top_artist = top_artist[0] if top_artist else None

    kpis.extend([
        {"label": "First play", "value": edges["first"][:10], "note": edges["first"][11:]},
        {"label": "Last play", "value": edges["last"][:10], "note": edges["last"][11:]},
    ])
    if streak:
        kpis.append({"label": "Longest daily streak", "value": f"{streak['n']} days",
                     "note": f"{streak['start']} → {streak['end']}"})
    if session:
        kpis.append({"label": "Longest session", "value": session, "fmt": "min"})
    if binge:
        note = f"{binge['label']} — {binge['sub']}" if binge["sub"] else binge["label"]
        kpis.append({"label": "Most played in one day",
                     "value": f"{binge['value']} plays", "note": note})
    if best_day:
        kpis.append({"label": "Heaviest day", "value": best_day[0]["mins"],
                     "fmt": "min", "note": best_day[0]["d"]})
    if top_artist:
        kpis.append({"label": "Top artist share",
                     "value": 100 * top_artist["n"] / n, "fmt": "pct",
                     "note": top_artist["artist"]})
    kpis.extend([
        {"label": "Shuffle plays", "value": 100 * shares["sh"] / n, "fmt": "pct"},
        {"label": "Offline plays", "value": 100 * shares["off"] / n, "fmt": "pct"},
        {"label": "Incognito plays", "value": 100 * shares["inc"] / n, "fmt": "pct"},
    ])
    if repeat:
        note = f"{repeat[0]['label']} — {repeat[0]['sub']}" if repeat[0]["sub"] else repeat[0]["label"]
        kpis.append({"label": "Longest on-repeat run",
                     "value": f"{repeat[0]['value']} plays", "note": note})
    era = q("""
        SELECT avg(cast(substr(m.release_date,1,4) AS int)) AS avg_year,
               avg(cast(substr(p.ts,1,4) AS int) - cast(substr(m.release_date,1,4) AS int)) AS lag
        FROM plays p JOIN track_meta m ON m.uri = p.track_uri
        WHERE m.release_date GLOB '[0-9][0-9][0-9][0-9]*'
    """)[0]
    if era["avg_year"] is not None:
        kpis.append({"label": "Avg release year", "value": f"{era['avg_year']:.0f}"})
        kpis.append({"label": "Avg release-to-play lag", "value": f"{era['lag']:.0f} years"})

    # Enrichment-only sections (need the Spotify API), skipped when absent.
    genre_rows = q("""
        SELECT p.artist AS artist, count(*) AS n FROM plays p
        WHERE p.artist IS NOT NULL GROUP BY p.artist ORDER BY n DESC LIMIT 300
    """)
    meta = {r["name"]: r["genres"] for r in q("SELECT * FROM artist_meta")}
    if meta:
        genres = Counter()
        for row in genre_rows:
            try:
                names = __import__("json").loads(meta.get(row["artist"]) or "[]")
            except ValueError:
                names = []
            for g in names:
                genres[g] += row["n"]
        if genres:
            sections.append({"type": "bars", "title": "Genres (top artists)", "fmt": "int",
                             "unit": "plays",
                             "items": [{"label": g, "sub": None, "value": v}
                                       for g, v in genres.most_common(15)]})

    # Last 50 plays (kept last, after every aggregate).
    recent = q("""
        WITH counts AS (
            SELECT coalesce(track_uri, track || '|' || artist) AS k, count(*) AS n
            FROM main.plays WHERE track IS NOT NULL GROUP BY k
        )
        SELECT r.ts, r.track, r.artist, r.track_uri, c.n AS plays
        FROM plays r LEFT JOIN counts c
          ON c.k = coalesce(r.track_uri, r.track || '|' || r.artist)
        WHERE r.track IS NOT NULL ORDER BY r.ts DESC LIMIT 50
    """)
    sections.append({"type": "tracks", "title": "Last 50 plays", "items": [
        {"ts": r["ts"], "track": r["track"], "artist": r["artist"],
         "uri": r["track_uri"], "plays": r["plays"] or 0} for r in recent]})

    return {"empty": False, "sections": sections,
            "status": {"plays": n, "first": edges["first"], "last": edges["last"]}}
