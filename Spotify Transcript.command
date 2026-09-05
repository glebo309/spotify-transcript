#!/bin/bash
# macOS launcher: double-click to open a Terminal window running the fetcher.
cd "$(dirname "$0")"
if ! command -v python3 >/dev/null 2>&1; then
  echo "python3 is not installed. Install it from https://www.python.org/downloads/ and try again."
  read -r -p "Press Enter to close."
  exit 1
fi
python3 spotify_transcript.py
