#!/bin/sh
set -eu

: "${ARGUS_DATA_VOLUME:=/data}"
: "${ARGUS_DATA_REPO:=/workspace/repos/argus-data}"
export ARGUS_DATA_VOLUME ARGUS_DATA_REPO

mkdir -p "$ARGUS_DATA_VOLUME/ARGUS"
touch "$ARGUS_DATA_VOLUME/ARGUS/.argus-volume-marker"

if [ ! -d "$ARGUS_DATA_REPO/.git" ]; then
    printf 'ARGUS data repository is missing: %s\n' "$ARGUS_DATA_REPO" >&2
    exit 1
fi

git config --global user.name "${GIT_AUTHOR_NAME:-ARGUS Core}"
git config --global user.email "${GIT_AUTHOR_EMAIL:-argus@wenxuanxu.uk}"
git config --global --add safe.directory "$ARGUS_DATA_REPO"

if [ -n "${GITHUB_PAT:-}" ]; then
    git config --global credential.helper '!f() { if [ "$1" = get ]; then printf "%s\n" "username=${GITHUB_OWNER:-WenxuanXu-source}" "password=${GITHUB_PAT}"; fi; }; f'
fi

exec "$@"
