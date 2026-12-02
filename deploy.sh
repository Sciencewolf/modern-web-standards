#!/bin/bash
# Build and (re)start Pi Drive in Docker on the Raspberry Pi.
#
#   ./deploy.sh          build the current checkout and (re)start the container
#   ./deploy.sh stop     stop and remove the container (data and secrets are kept)
#
# Settings (environment variables, all optional):
#   PORT=8090                      host port, bound to 127.0.0.1 only (cloudflared runs on the host)
#   DATA=/srv/pi-drive/data        storage root on the host (bind mount)
#   ENV_FILE=/etc/pi-drive/prod.env  secrets; generated on the first run, mode 600
#   GUEST_FOLDER=guest  CORS_ORIGINS=*  MAX_UPLOAD_MB=512  RATE_LIMIT="30 per minute"
set -euo pipefail

NAME=pi-drive
IMAGE=pi-drive:latest
PORT="${PORT:-8090}"
DATA="${DATA:-/srv/pi-drive/data}"
ENV_FILE="${ENV_FILE:-/etc/pi-drive/prod.env}"

if [[ "${1:-}" == "stop" ]]; then
    docker rm -f "$NAME" >/dev/null 2>&1 && echo "✔ $NAME stopped and removed" || echo "– $NAME was not running"
    exit 0
elif [[ -n "${1:-}" ]]; then
    echo "Usage: $0 [stop]" >&2
    exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

GIT_SHA="$(git rev-parse --short HEAD 2>/dev/null || echo unknown)"
echo "Building $IMAGE ($GIT_SHA)"
docker build -t "$IMAGE" --label "git.sha=$GIT_SHA" .

# The container runs as an unprivileged user; the data directory must belong to it.
APP_UID="$(docker run --rm --entrypoint id "$IMAGE" -u)"
APP_GID="$(docker run --rm --entrypoint id "$IMAGE" -g)"
if [[ ! -d "$DATA" ]]; then
    echo "Creating $DATA (owner $APP_UID:$APP_GID)"
    sudo install -d -o "$APP_UID" -g "$APP_GID" -m 750 "$DATA"
elif [[ "$(stat -c '%u:%g' "$DATA")" != "$APP_UID:$APP_GID" ]]; then
    echo "Fixing ownership of $DATA -> $APP_UID:$APP_GID"
    sudo chown -R "$APP_UID:$APP_GID" "$DATA"
fi

# Secrets live outside the repo. Missing ones are generated once and kept across redeploys.
if [[ ! -f "$ENV_FILE" ]]; then
    echo "Creating $ENV_FILE"
    sudo install -d -m 755 "$(dirname "$ENV_FILE")"
    sudo install -m 600 -o "$(id -u)" -g "$(id -g)" /dev/null "$ENV_FILE"
fi
ensure_secret() {  # ensure_secret VAR BYTES
    if ! grep -q "^$1=" "$ENV_FILE"; then
        echo "$1=$(openssl rand -hex "$2")" >> "$ENV_FILE"
        echo "Generated $1 in $ENV_FILE"
    fi
}
ensure_secret OWNER_PASSWORD 18
ensure_secret GUEST_PASSWORD 18

docker rm -f "$NAME" >/dev/null 2>&1 || true
docker run -d \
    --name "$NAME" \
    --restart unless-stopped \
    -p "127.0.0.1:$PORT:8080" \
    --mount "type=bind,source=$DATA,target=/app/data" \
    --env-file "$ENV_FILE" \
    -e TRUST_PROXY=1 \
    -e GUEST_FOLDER="${GUEST_FOLDER:-guest}" \
    -e CORS_ORIGINS="${CORS_ORIGINS:-*}" \
    -e MAX_UPLOAD_MB="${MAX_UPLOAD_MB:-512}" \
    -e RATE_LIMIT="${RATE_LIMIT:-30 per minute}" \
    "$IMAGE" >/dev/null

echo -n "Waiting for the health check"
for _ in $(seq 60); do
    status="$(docker inspect -f '{{.State.Health.Status}}' "$NAME" 2>/dev/null || echo missing)"
    [[ "$status" == healthy ]] && break
    [[ "$status" == unhealthy || "$status" == missing ]] && break
    echo -n "."
    sleep 2
done
echo
if [[ "$status" != healthy ]]; then
    echo "✘ $NAME is $status. Logs:" >&2
    docker logs --tail 30 "$NAME" >&2
    exit 1
fi

echo "✔ $NAME ($GIT_SHA) is healthy on http://127.0.0.1:$PORT"
owner_user="$(grep '^OWNER_USER=' "$ENV_FILE" | cut -d= -f2- || true)"
guest_user="$(grep '^GUEST_USER=' "$ENV_FILE" | cut -d= -f2- || true)"
echo "  owner: ${owner_user:-aron} (password: OWNER_PASSWORD in $ENV_FILE)"
echo "  guest: ${guest_user:-guest} / $(grep '^GUEST_PASSWORD=' "$ENV_FILE" | cut -d= -f2-)"
