#!/bin/bash
#
# Copyright 2026, Proofcraft Pty Ltd
#
# SPDX-License-Identifier: BSD-2-Clause
#

# Any failure below should result in the output `false`, i.e. callers will get "something changed".

set -o pipefail

export GH_TOKEN="${INPUT_TOKEN}"
PR=$(jq -r '.pull_request.number' "${GITHUB_EVENT_PATH}")

# file names of the PR, including old names of renamed files
if gh api --paginate "repos/${GITHUB_REPOSITORY}/pulls/${PR}/files?per_page=100" \
          --jq '.[] | .filename, (.previous_filename // empty)' | \
   python3 "${SCRIPTS}/../ignored-paths-only/ignored_paths_only.py"
then
  RESULT=true
else
  RESULT=false
fi

echo "ignored_only=${RESULT}" >> "${GITHUB_OUTPUT}"
