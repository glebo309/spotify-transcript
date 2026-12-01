# Spotify Transcript Fetcher

Save a podcast episode’s transcript as Markdown, plain text, SRT subtitles or JSON. Paste a Spotify episode link to find captions published by the show in its public RSS feed. This works without a Spotify account on macOS, Windows and Linux with Python 3.8 or newer. Use the standalone `spotify_transcript.py` file or download the repository ZIP for a double-click launcher. The tool uses the standard library.

## Public transcripts

The tool reads the episode title, show and release date from Spotify’s public embed, then looks up the show’s RSS feed via Apple Podcasts. It checks the show title and requires one RSS episode with the same title and UTC publication date. The tool looks for WebVTT or SRT captions in a [podcast transcript tag](https://podcasting2.org/docs/podcast-namespace/tags/transcript). Some shows only offer a transcript inside Spotify.

The CLI and double-click launchers try publisher captions first, then local transcription if configured. If you already have a login configured, the existing Spotify fetcher can serve as a fallback. The public feed never receives your Spotify credentials. A failed interactive login still lets you continue with public captions.

## Local transcription on Apple Silicon

If an episode has public audio and no usable publisher captions, the fetcher can generate timed text locally with MLX Whisper. For a one-time setup with Homebrew and uv, run:

```sh
brew install ffmpeg
uv tool install mlx-whisper --python 3.12
uv tool update-shell
uvx --from huggingface_hub hf download mlx-community/whisper-large-v3-turbo
```

Open a new terminal and run the usual episode command. The speech engine and its roughly 1.6 GB model are optional. The fetcher checks the Hugging Face cache or a local model directory supplied via `SPOTIFY_TRANSCRIPT_MLX_MODEL`. It downloads the show's public RSS audio to a temporary directory and runs recognition offline. The temporary audio is removed after processing. Generated files have `(local transcription)` in the filename. Check names and technical terms against the audio. Use `--captions-only` to skip recognition. [MLX Whisper](https://pypi.org/project/mlx-whisper/) · [Model](https://huggingface.co/mlx-community/whisper-large-v3-turbo)

## Quick start (double-click)

1. Download this repository (green *Code* button, *Download ZIP*) and unzip it.
2. Double-click the launcher for your system:
   - macOS: `Spotify Transcript.command` (if macOS refuses to open it, right-click, *Open*, or run `chmod +x "Spotify Transcript.command"` once)
   - Windows: `Spotify Transcript.bat`
   - Linux: `spotify-transcript.sh`
3. A terminal window opens and asks you, in order:
   - the episode links (paste one per line, empty line to start)
   - where to save (default: your Downloads folder)
   - the format (`md` Markdown, `txt` plain text, `srt` subtitles, `json` raw data)
4. The transcript lands in the folder you chose, named `Show - Episode.md`.

Your folder and format are remembered for next time.

## Command line

```
python3 spotify_transcript.py URL [URL ...]           # save to Downloads (or the remembered folder) as Markdown
python3 spotify_transcript.py URL -o ~/Desktop -f srt # choose folder and format
python3 spotify_transcript.py URL -t                  # add [m:ss] timestamps to each paragraph
python3 spotify_transcript.py URL --feed RSS_URL      # use the publisher’s feed directly
python3 spotify_transcript.py --feed RSS_URL --episode-guid GUID  # use its exact item GUID without Spotify
python3 spotify_transcript.py --forget                # delete the remembered login and settings
```

Links may be `https://open.spotify.com/episode/ID`, `spotify:episode:ID`, or just the 22 character id. If a show has changed names, has duplicate titles on the same day, or is missing from the catalog, use the RSS URL and item GUID form.

Exit codes: `0` success, `1` error, `2` at least one episode had no transcript.

## Output

**Markdown and plain text** include the episode and show title and group cues into paragraphs. Use `-t` for timestamps. Markdown also links to the publisher’s original captions.

**SRT** retains the published start and end time of each cue. **JSON** contains the cue text, timing in milliseconds, language when supplied and the original caption URL. The legacy Spotify fallback keeps its original output format, including any chapter, speaker or word-level timing data supplied by Spotify.

## Tests

```
python3 -m unittest discover -s tests -v
```

The offline tests exercise feed discovery, episode matching, interactive entry, caption formats, timing and legacy rendering.

## Notes

The command contacts Spotify for public episode metadata, Apple Podcasts to discover a feed, and the publisher to read its feed and captions. Providing both the feed and the GUID skips catalog requests. The optional legacy authenticated fallback can fail if Spotify changes its private endpoints. Transcripts belong to the podcast’s rights holders.

## License

MIT
