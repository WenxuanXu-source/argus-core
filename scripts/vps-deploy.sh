#!/bin/sh
set -eu

cd "$(dirname "$0")/.."
for command in docker git; do
    command -v "$command" >/dev/null
done
docker compose version >/dev/null

test -f .env
test -d ../repos/argus-data/.git

docker compose up -d --build
docker compose ps
