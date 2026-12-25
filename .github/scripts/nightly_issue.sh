#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
# One issue for a nightly check, whatever the number of nights it fails: opened
# at the first failure, rewritten at the next ones, closed by a night that
# passes. Only an issue this workflow opened itself is ever touched.
#
#   nightly_issue.sh <success|failure> <title> <file with the body>
#
# Needs GH_TOKEN (issues: write), GITHUB_REPOSITORY, GITHUB_SERVER_URL and GITHUB_RUN_ID.
set -euo pipefail

result=$1
title=$2
body=$3
run="$GITHUB_SERVER_URL/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID"
issues="repos/$GITHUB_REPOSITORY/issues"

number=$(TITLE="$title" gh api --method GET "$issues" -f state=open -f creator='github-actions[bot]' -F per_page=100 \
  --jq '[.[] | select(.pull_request == null and .title == env.TITLE)][0].number // empty')

case "$result" in
  failure)
    if [ -n "$number" ]; then
      gh api --method PATCH "$issues/$number" -F body=@"$body" --jq '"updated: " + .html_url'
    else
      gh api --method POST "$issues" -f title="$title" -f 'labels[]=bug' -F body=@"$body" --jq '"opened: " + .html_url'
    fi
    ;;
  success)
    if [ -z "$number" ]; then echo "nothing to close"; exit 0; fi
    gh api --method POST "$issues/$number/comments" -f body="It passes again: $run" --silent
    gh api --method PATCH "$issues/$number" -f state=closed -f state_reason=completed --jq '"closed: " + .html_url'
    ;;
  *)
    echo "neither a success nor a failure ($result): the issue stays as it is"
    ;;
esac
