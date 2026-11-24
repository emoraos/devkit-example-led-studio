# File version: 0.3.34
# SPDX-License-Identifier: MIT
"""Check the version manifest against the checkout's exact Git index."""

import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[a-z0-9]+(?:\.[a-z0-9]+)*)?")
MARKER = re.compile(r"(?:#|//|/\*|<!--) File version: (\S+)(?: \*/| -->)?")
COMMENTABLE = {".py", ".js", ".mjs", ".css", ".html", ".md", ".toml"}
NOTICE_FILES = {"LICENSE", "THIRD_PARTY_NOTICES.md"}


def main():
    """Print all missing, stale or inconsistent records and return an exit code."""
    records = json.loads((ROOT / "file_versions.json").read_text(encoding="utf-8"))
    if records.get("schema") != 1 or not isinstance(records.get("files"), dict):
        print("file_versions.json must contain schema 1 and a files object", file=sys.stderr)
        return 1
    files = records["files"]
    output = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT)
    tracked = {name.decode("utf-8") for name in output.split(b"\0") if name}
    errors = [f"Missing version: {name}" for name in sorted(tracked - files.keys())]
    errors += [f"Untracked manifest entry: {name}" for name in sorted(files.keys() - tracked)]
    for name in sorted(tracked & files.keys()):
        version = files[name]
        if not isinstance(version, str) or not VERSION.fullmatch(version):
            errors.append(f"Invalid version: {name}")
            continue
        path = ROOT / name
        if not path.is_file():
            errors.append(f"Missing tracked file: {name}")
        elif name not in NOTICE_FILES and (path.suffix in COMMENTABLE or name in {".gitignore", "MANIFEST.in"}):
            with path.open(encoding="utf-8") as source:
                header = [source.readline().rstrip() for _ in range(6)]
            markers = [match[1] for line in header if (match := MARKER.fullmatch(line))]
            if markers != [version]:
                errors.append(f"Expected one File version: {version} header in {name}")
    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    print(f"{len(tracked)} tracked files have versions.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
