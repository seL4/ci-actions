# Copyright 2026, Proofcraft Pty Ltd
#
# SPDX-License-Identifier: BSD-2-Clause

"""
Read file names from stdin and path patterns from the environment variable
INPUT_PATHS, both one per line. Succeed if there is at least one file and all
files match one of the patterns.

`*` and `**` are supported, `**/` also matches the empty path.
"""

import os
import re
import sys

GLOBS = {'**/': '(?:.*/)?', '**': '.*', '*': '[^/]*'}

# Max number of files GitHub returns for a pull request.
MAX_FILES = 3000


def to_regex(pattern: str) -> re.Pattern:
    parts = re.split(r'(\*\*/|\*\*|\*)', pattern)
    return re.compile(''.join(GLOBS.get(part) or re.escape(part) for part in parts))


if __name__ == '__main__':
    patterns = [to_regex(p.strip()) for p in os.environ.get("INPUT_PATHS", "").splitlines()
                if p.strip()]
    files = sys.stdin.read().splitlines()
    other = [f for f in files if not any(p.fullmatch(f) for p in patterns)]

    print(f"{len(other)} of {len(files)} changed file names do not match the path patterns.")
    sys.exit(0 if files and not other and len(files) < MAX_FILES else 1)
