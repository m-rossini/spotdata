"""Standalone Spotify updater: poll recent plays into the shared database."""
import time

import app
import store


def log(message):
    print(f"[sync {time.strftime('%Y-%m-%d %H:%M:%S')}] {message}", flush=True)


def sync_once():
    """Run one poll; returns collect_recent's result, or None if not connected."""
    conn = store.connect()
    try:
        if not store.get_tokens(conn):
            return None
        return app.collect_recent(conn)
    finally:
        conn.close()


def run(interval):
    log(f"polling Spotify every {interval // 60} min")
    while True:
        log("checking recent plays")
        try:
            result = sync_once()
            if result is None:
                log("not connected")
            else:
                log(f"{result['received']} recent, +{result['inserted']} new")
        except Exception as exc:  # a dead network must not kill the updater
            log(f"failed: {exc}")
        time.sleep(interval)


if __name__ == "__main__":
    run(app.SYNC_MINUTES * 60)
