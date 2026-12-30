#!/usr/bin/env bash
# Put the website on a server, or update it with the figures now on this computer.
# The real database is only read. Run it again after any change (docs/hosting.md).
# Usage, from the repository root:   deploy/send.sh ubuntu@SERVER_IP [site address]
# Without an address the site gets one made from the IP: https://3-14-15-92.sslip.io
# WI_SSH holds the ssh command when it needs a key, e.g. WI_SSH="ssh -i ~/.ssh/weekly-intel"
set -euo pipefail

host=${1:?usage: deploy/send.sh ubuntu@SERVER_IP [site address]}
ip=${host#*@}
address=${2:-${ip//./-}.sslip.io}
data=${WI_DATA:-$HOME/weekly-intel-data}
db=${WI_REAL_DB_CONTAINER:-weekly-intel-real-db-1}
login=$data/site-login.txt
export DOCKER_DEFAULT_PLATFORM=${WI_SERVER_PLATFORM:-linux/amd64}
here=/opt/weekly-intel
compose="sudo docker compose --env-file .env -f deploy/compose.yaml -f deploy/compose.server.yaml"

remote() { ${WI_SSH:-ssh} "$host" "set -eu; $1"; }

echo "1/6 Building the two images"
deploy/build.sh weekly-intel-backend:server
docker build -t weekly-intel-frontend:server frontend

echo "2/6 Preparing the server"
remote "command -v docker >/dev/null || {
    sudo apt-get update -q; sudo DEBIAN_FRONTEND=noninteractive apt-get install -yq docker.io docker-compose-v2; }
  sudo mkdir -p $here; sudo chown \"\$(id -u):\$(id -g)\" $here"

echo "3/6 Sending the settings and the company reports"
tar -c deploy/compose.yaml deploy/compose.server.yaml deploy/Caddyfile.server deploy/postgres |
    remote "tar -x --no-same-owner -C $here"
reports=()
for company in amzn cat jpm msft nvda orcl; do reports+=("reports/$company"); done
tar -c -C "$data" "${reports[@]}" | remote "tar -x --no-same-owner -C $here"

if ! remote "test -f $here/.env"; then
    # The database passwords are made on the server and never leave it. The site's password is
    # made here, kept in a file only you can read, and sent as a hash.
    password=$(openssl rand -hex 12)
    hash=$(printf '%s\n' "$password" | docker run --rm -i --platform "$(docker version -f '{{.Server.Os}}/{{.Server.Arch}}')" caddy:2 caddy hash-password)
    (umask 077; printf 'https://%s\nuser: guest\npassword: %s\n' "$address" "$password" >"$login")
    remote "umask 077; secret() { openssl rand -hex 24; }
      { echo POSTGRES_USER=weekly_intel; echo POSTGRES_DB=weekly_intel
        echo POSTGRES_PASSWORD=\$(secret)
        echo WI_PIPELINE_DB_PASSWORD=\$(secret); echo WI_API_DB_PASSWORD=\$(secret)
        echo WI_HTTP_PORT=80; echo WI_SITE_ADDRESS=$address
        echo '# private asks for the password; public lets everyone in'
        echo WI_SITE_ACCESS=private; echo WI_SITE_USER=guest
        cat; } >$here/.env" <<<"WI_SITE_PASSWORD_HASH='$hash'"
fi

echo "4/6 Sending the images (the longest step)"
docker save weekly-intel-backend:server weekly-intel-frontend:server | gzip -1 |
    remote "gunzip | sudo docker load"

echo "5/6 Copying the database"
remote "cd $here; $compose up -d --wait db"
# One transaction: if anything fails, the server keeps the data it had.
docker exec "$db" sh -c 'pg_dump -U "$POSTGRES_USER" -Fc "$POSTGRES_DB"' |
    remote "cd $here; $compose exec -T db pg_restore -U weekly_intel -d weekly_intel \
        --clean --if-exists --no-owner --single-transaction --exit-on-error"
# A restored database has no statistics, and without them a company page takes seconds.
remote "cd $here; $compose exec -T db vacuumdb -U weekly_intel -d weekly_intel --analyze --quiet"

echo "6/6 Starting the site"
remote "cd $here; $compose up -d --no-build --wait db api web proxy
  $compose restart proxy  # it reads its rules only when it starts
  sudo docker image prune -f >/dev/null"
echo "Done. The address and the password are in $login"
