#!/usr/bin/env bash
set -euo pipefail
: "${GITHUB_ISSUE_URL:?missing issue URL}"
: "${GITHUB_REPOSITORY:?missing repository}"
[[ "$GITHUB_ISSUE_URL" == "${GITHUB_SERVER_URL:-https://github.com}/$GITHUB_REPOSITORY/issues/"* ]]
