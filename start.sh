#!/bin/sh
# Start your own copy of FilingTrace, or start it again after `git pull`.
#
# The first run writes the settings file .env, with new passwords for the database. Everything
# that is downloaded later stays in Docker volumes on this computer, and a new start keeps it.
set -eu
cd "$(dirname "$0")"

stop() {
    echo "$1" >&2
    exit 1
}

command -v git >/dev/null || stop "Git is needed: https://git-scm.com/downloads"
git rev-parse HEAD >/dev/null 2>&1 || stop "Get the code with 'git clone': a downloaded ZIP does not say which version it is."
docker compose version >/dev/null 2>&1 || stop "Docker with Compose is needed: https://docs.docker.com/get-started/get-docker/"
docker info >/dev/null 2>&1 || stop "Docker is installed but not running, or this user may not use it. Start it and try again."

if [ ! -f .env ]; then
    settings=$(mktemp)
    trap 'rm -f "$settings"' EXIT
    while IFS= read -r line; do
        case $line in
            *PASSWORD=change-me*) line="${line%%=*}=$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n')" ;;
        esac
        printf '%s\n' "$line"
    done <.env.example >"$settings"
    (umask 077 && cat "$settings" >.env)
    echo "Settings written to .env"
fi
docker compose config --quiet || stop "Compare .env with .env.example: a setting is missing."

echo "Building. The first time takes a few minutes."
deploy/build.sh
docker compose build web
docker compose up -d
address=$(sed -n 's/^WI_SITE_ADDRESS=//p' .env)
if [ -n "$address" ]; then
    echo "FilingTrace is running at https://$address"
else
    echo "FilingTrace is running at http://localhost:$(docker compose port proxy 8080 | sed 's/.*://')"
fi
