#!/usr/bin/env bash
# Deploy SpotData (app + a consistent snapshot of the SQLite DB) over SSH.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TARGET="${TARGET:?TARGET=user@machine is required}"
REMOTE_DIR="${REMOTE_DIR:-spotdata}"
DB="${DB:?DB is required}"
PORT="${PORT:-8890}"

case "$REMOTE_DIR" in
  ''|/*|*..*|*[!A-Za-z0-9._/-]*)
    echo "Error: REMOTE_DIR must be a relative path without '..' or spaces: $REMOTE_DIR" >&2
    exit 1 ;;
esac
case "$PORT" in
  ''|*[!0-9]*) echo "Error: PORT must be numeric: $PORT" >&2; exit 1 ;;
esac
[ -f "$ROOT/.env" ] || { echo "Error: .env missing — run make init" >&2; exit 1; }
[ -f "$DB" ] || { echo "Error: database not found: $DB" >&2; exit 1; }

SSH=(ssh -o ConnectTimeout=10)
remote() { "${SSH[@]}" "$TARGET" "$@"; }

echo "[deploy] probing $TARGET"
COMPOSE=$(remote 'if command -v docker >/dev/null 2>&1 && docker compose version >/dev/null 2>&1; then echo "docker compose"; elif command -v podman >/dev/null 2>&1 && podman compose version >/dev/null 2>&1; then echo "podman compose"; elif command -v podman-compose >/dev/null 2>&1; then echo "podman-compose"; else exit 1; fi') || {
  echo "Error: target needs Docker or Podman with Compose" >&2
  exit 1
}

remote "mkdir -p \"\$HOME/$REMOTE_DIR/data\""

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

# SQLite's backup API includes WAL contents without copying live files.
python3 - "$DB" "$TMP/spotdata.db" <<'PY'
import sqlite3, sys
src, dst = sys.argv[1:]
with sqlite3.connect(src, timeout=10) as s, sqlite3.connect(dst) as d:
    s.backup(d)
PY
chmod 600 "$TMP/spotdata.db"

echo "[deploy] uploading app and database to $TARGET:$REMOTE_DIR"
tar -C "$ROOT" -czf - \
  app.py importer.py stats.py store.py sync.py \
  Containerfile compose.yaml requirements.txt static \
  | remote "tar -C \"\$HOME/$REMOTE_DIR\" -xzf -"

remote "cat > \"\$HOME/$REMOTE_DIR/.env\" && chmod 600 \"\$HOME/$REMOTE_DIR/.env\"" < "$ROOT/.env"
remote "cat > \"\$HOME/$REMOTE_DIR/data/.spotdata.db.new\"" < "$TMP/spotdata.db"

echo "[deploy] restarting containers"
remote "set -e
cd \"\$HOME/$REMOTE_DIR\"
export PORT=$PORT DATA_DIR=\"\$HOME/$REMOTE_DIR/data\" DB_NAME=spotdata.db
if [ \"$COMPOSE\" != 'docker compose' ] && [ \"\$(podman info --format '{{.Host.Security.Rootless}}' 2>/dev/null)\" = true ]; then
  # Keep containers alive after SSH exits; rootless podman maps container uid 0 to the user.
  loginctl enable-linger \"\$(id -un)\" >/dev/null 2>&1 || true
  export HOST_UID=0 HOST_GID=0
else
  export HOST_UID=\$(id -u) HOST_GID=\$(id -g)
fi
$COMPOSE down >/dev/null 2>&1 || true
if [ -f data/spotdata.db ]; then cp -f data/spotdata.db data/spotdata.db.bak; fi
mv -f data/.spotdata.db.new data/spotdata.db
rm -f data/spotdata.db-wal data/spotdata.db-shm
$COMPOSE up -d --build
$COMPOSE ps"

HOST="${TARGET#*@}"
URL="http://${HOST}:${PORT}/"
if curl -fsS -m 10 -o /dev/null "$URL"; then
  echo "[deploy] ready: $URL"
else
  echo "[deploy] warning: $URL not reachable yet from this machine"
fi
