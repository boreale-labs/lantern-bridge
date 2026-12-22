#!/usr/bin/env bash
# Is every submodule (.gitmodules: the SDK, the site's library) on a vX.Y.Z
# tag of its repository? main may follow a commit; a release may not.
# Used on the release pull request by release-check.yml and release-gate.yml.
# The submodules need not be checked out: the commit is read from HEAD, the
# tags from the remote.
#
#   check_pins.sh [<checkout>]
set -euo pipefail

cd "${1:-.}"
paths=$(git config --file .gitmodules --get-regexp '^submodule\..*\.path$')
failed=0
while read -r key path; do
  name=${key#submodule.}
  name=${name%.path}
  url=$(git config --file .gitmodules "submodule.$name.url")
  commit=$(git rev-parse --verify --quiet "HEAD:$path") || { echo "::error::$path is in .gitmodules but not in the commit"; failed=1; continue; }
  tags=$(git ls-remote --tags "$url" 'v*')
  # An annotated tag is listed twice: the tag, then its commit (^{})
  tag=$(awk -v c="$commit" '$1 == c { sub("refs/tags/", "", $2); sub(/\^\{\}$/, "", $2); print $2 }' <<< "$tags" \
    | grep -E '^v[0-9]+\.[0-9]+\.[0-9]+$' | sort -V | tail -n 1) || tag=
  if [ -n "$tag" ]; then
    echo "$path is $tag" | tee -a "${GITHUB_STEP_SUMMARY:-/dev/null}"
  else
    echo "::error::$path is on $commit, which is no release of $url: move it to a vX.Y.Z tag first"
    failed=1
  fi
done <<< "$paths"
exit "$failed"
