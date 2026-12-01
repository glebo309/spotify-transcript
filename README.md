# Spotify Transcript Fetcher

Save a transcript displayed in Spotify’s web player as Markdown, plain text, JSON or timed subtitles. On the first run a browser opens for you to sign in to Spotify. The fetcher then reopens the same browser profile headlessly and visits the episode. Later runs stay headless while Spotify recognizes the session. When Spotify shows its login screen again, the fetcher opens a window for you to renew the session.

## Setup

Download and unpack the full repository. Install Playwright into the same Python environment you use for the fetcher. Google Chrome is supported. If Chrome is absent, install Chromium with the second command.

```sh
python3 -m pip install "playwright>=1.51"
python3 -m playwright install chromium
```

Run the script with a Spotify episode link or double-click the launcher for your system to choose links, an output folder and a format.

```sh
python3 spotify_transcript.py EPISODE_URL
python3 spotify_transcript.py EPISODE_URL -o ~/Downloads -f txt
python3 spotify_transcript.py --login EPISODE_URL
```

Sign in through Spotify’s own page using the browser window the fetcher opens. Its browser profile lives in `~/.config/spotify-transcript/browser-profile`, independently of your everyday browser. The browser retains the session. The fetcher does not ask for a password, copy cookies from other profiles, or export authentication tokens. To remove this session from the computer, close the fetcher and remove its dedicated profile directory. `--forget` clears the fetcher’s output preferences and legacy token cache.

## Spotify episode access

Use the Spotify account that has access to the episode. The fetcher looks for transcript controls and text displayed on that episode’s web page. Subscription access allows playback where Spotify supports it. Transcript availability also depends on the episode, account and player. A missing transcript returns exit code 2. A connection or sign-in error returns 1. Spotify documents listener transcript availability in its mobile app. [Spotify transcript guide](https://support.spotify.com/us/creators/article/managing-episode-transcripts-on-spotify/)

Markdown, text and JSON can represent untimed text. Use `-t` for available timestamps. SRT requires a displayed start and end time for each cue. Output goes to Downloads by default.

## Optional publisher mode

Use `--publisher` to look up public captions in the show’s RSS feed. This mode works with a standalone copy of `spotify_transcript.py` and Python’s standard library. It can use Apple Podcasts to discover the feed or accept an explicit feed URL and episode GUID.

```sh
python3 spotify_transcript.py EPISODE_URL --publisher
python3 spotify_transcript.py EPISODE_URL --publisher --captions-only
python3 spotify_transcript.py --feed RSS_URL --episode-guid GUID
```

On Apple Silicon, publisher mode can also transcribe a public audio enclosure locally when captions are unavailable. Install ffmpeg and MLX Whisper and cache the model once.

```sh
brew install ffmpeg
uv tool install mlx-whisper --python 3.12
uv tool update-shell
uvx --from huggingface_hub hf download mlx-community/whisper-large-v3-turbo
```

Generated files include `(local transcription)` in the filename. To use an existing local model directory, set `SPOTIFY_TRANSCRIPT_MLX_MODEL`. Use `--captions-only` with publisher mode to skip local recognition.

## Tests

```sh
python3 -m unittest discover -s tests -v
```

## License

MIT
