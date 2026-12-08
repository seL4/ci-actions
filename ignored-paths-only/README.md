<!--
     Copyright 2026, Proofcraft Pty Ltd

     SPDX-License-Identifier: CC-BY-SA-4.0
-->

# Ignored Paths Only

This action checks whether all files changed in a pull request match a list of
path patterns. Can be used where the `paths-ignore` trigger filter does not
work, e.g. on the job or step level.

The action reads the list of changed files from the GitHub API for
`pull_request` and `pull_request_target` events, so it does not need a repo
checkout.

## Content

The entry point is the script [steps.sh], the filter logic is in
[ignored_paths_only.py].

[steps.sh]: ./steps.sh
[ignored_paths_only.py]: ./ignored_paths_only.py

## Arguments

Input:

- `paths`: on path pattern per line. `*` and `**` are supported. Negated
  patterns (`!`) and `?`, `+`, and `[]` are not supported.
- `token`: GitHub token for reading the list of changed files. Default is the
  workflow token.

Output:

- `ignored_only`: `true` if all changed files match one of the patterns. `false`
  otherwise or if `paths` is empty, the event is not a pull request, there are
  more changed files than the GitHub API wants to list, or the GitHub API call
  otherwise fails.

## Example

```yaml
jobs:
  detect:
    runs-on: ubuntu-latest
    outputs:
      ignored_only: ${{ steps.paths.outputs.ignored_only }}
    steps:
    - id: paths
      uses: seL4/ci-actions/ignored-paths-only@master
      with:
        paths: |
          manual/**
          *.md

  build:
    needs: detect
    if: ${{ needs.detect.outputs.ignored_only != 'true' }}
    ...
```
