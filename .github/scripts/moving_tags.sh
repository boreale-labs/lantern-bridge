#!/usr/bin/env bash
# The names of the container image that follow a release X.Y.Z, on one line:
# X.Y, X (from 1.0.0 on), stable and latest. Each only when X.Y.Z is the
# newest it covers, so that a fix to an old version, or an old release
# published again, moves nothing back.
#
#   git ls-remote ... | moving_tags.sh X.Y.Z     (every released version on the input)
set -euo pipefail

version=$1
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "not a version: $version" >&2; exit 1; }
released=$({ cat; echo; echo "$version"; } | grep -E '^[0-9]+\.[0-9]+\.[0-9]+$')
major=${version%%.*}
minor=${version%.*}

newest() { # of the versions that start with $1
  awk -v p="$1" 'index($0, p) == 1' <<< "$released" | sort -V | tail -n 1
}

tags=()
if [ "$(newest "$minor.")" = "$version" ]; then tags+=("$minor"); fi
if [ "$major" != 0 ] && [ "$(newest "$major.")" = "$version" ]; then tags+=("$major"); fi
if [ "$(newest "")" = "$version" ]; then tags+=(stable latest); fi
echo "${tags[*]}"
