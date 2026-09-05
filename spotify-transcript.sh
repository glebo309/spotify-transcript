#!/bin/sh
# Linux launcher (mark executable, then double-click or run in a terminal).
cd "$(dirname "$0")" && exec python3 spotify_transcript.py "$@"
