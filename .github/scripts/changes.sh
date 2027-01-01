#!/usr/bin/env bash
# Which parts of the repository a run has to check, from the files it
# changes: one line `<part>=true|false` per part, for $GITHUB_OUTPUT
# (ci.yml's `changes` job). Every part runs when the list cannot be known
# (a scheduled or manual run, a new branch, a failed fetch) or when the CI
# itself changes.
#
#   changes.sh <event> [<before>]
#
# For a pull request, the checkout is GitHub's merge commit (two commits
# deep): its first parent is the base branch, so HEAD^1..HEAD is the pull
# request's change. For a push, <before> is the commit the branch was on.
set -euo pipefail

event=$1
before=${2:-}
parts=(python docker browser release workflows packaging)

all() {
  for part in "${parts[@]}"; do echo "$part=true"; done
  exit 0
}

case "$event" in
  pull_request)
    files=$(git diff --name-only HEAD^1 HEAD) || all
    ;;
  push)
    if [ -z "$before" ] || [ "$before" = 0000000000000000000000000000000000000000 ]; then all; fi
    git fetch --quiet --depth=1 origin "$before" || all
    files=$(git diff --name-only "$before" HEAD) || all
    ;;
  *)
    all
    ;;
esac

echo "Files changed:" >&2
awk '{ print "  " $0 }' <<< "$files" >&2

# What every part shares: the CI's own entry, scripts and actions
if grep -qE '^\.github/(workflows/ci\.yml|scripts/|actions/)' <<< "$files"; then all; fi

# What each part is made of: the code and its lock, the SDK submodule, the
# files every part reads, and its own workflow. The site, the documents and
# the plans change nothing here (site.yml checks the site).
shared='^(src|tests)/|^(pyproject\.toml|uv\.lock|\.gitmodules|REUSE\.toml)$|^sdk$|^LICENSES/'
declare -A pattern=(
  [python]="$shared|^tools/[^/]+\.py$|^\.github/workflows/python\.yml$"
  [docker]="^src/|^(Dockerfile|\.dockerignore|pyproject\.toml|uv\.lock)$|^sdk$|^\.github/workflows/(docker|publish-image)\.yml$"
  [browser]="^src/|^tests/browser/|^tools/ci_summary\.py$|^(pyproject\.toml|uv\.lock)$|^sdk$|^\.github/workflows/browser\.yml$"
  [release]="^src/|^tools/|^(Dockerfile|\.dockerignore|pyproject\.toml|uv\.lock)$|^sdk$|^(release-please-config|\.release-please-manifest)\.json$|^\.github/workflows/(release[^/]*|macos)\.yml$"
  [workflows]='^\.github/|^Dockerfile$|^tools/zizmor-requirements\.txt$'
  [packaging]="^packaging/|^tools/packaging_check\.py$|^(Dockerfile|\.dockerignore)$|^\.github/workflows/packaging\.yml$"
)
for part in "${parts[@]}"; do
  if grep -qE "${pattern[$part]}" <<< "$files"; then echo "$part=true"; else echo "$part=false"; fi
done
