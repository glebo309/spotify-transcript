#!/usr/bin/env python3
"""
Spotify Transcript Fetcher
==========================

Save podcast transcripts as Markdown, plain text, SRT subtitles, or JSON.
Public publisher captions can be retrieved without a Spotify login.

Double-click the launcher or run:

    python3 spotify_transcript.py URL -o ~/Downloads
    python3 spotify_transcript.py --feed RSS_URL --episode-guid GUID

Repository: https://github.com/glebo309/spotify-transcript
License: MIT
"""
import argparse
import datetime as dt
from email.utils import parsedate_to_datetime
import getpass
import hashlib
import hmac
import html
import http.cookiejar
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import wave

from urllib.parse import urlencode, urljoin, urlsplit
import xml.etree.ElementTree as ET

__version__ = "1.1.0"

CONFIG_DIR = os.path.join(os.path.expanduser("~"), ".config", "spotify-transcript")
CONFIG_FILE = os.path.join(CONFIG_DIR, "config.json")
CACHE_FILE = os.path.join(CONFIG_DIR, "cache.json")
SECRETS_URL = "https://raw.githubusercontent.com/CycloneAddons/spotify-token-generator/main/secrets/secretDict.json"
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36")
FORMATS = ("md", "txt", "srt", "json")
BROWSERS = ("chrome", "firefox", "safari", "edge", "brave", "vivaldi", "opera", "chromium")

# Spotify's web-player TOTP secret bytes, per version. Bundled fallback; refreshed
# from SECRETS_URL at most once a day. Last verified working: 2026-09-05.
BUNDLED_SECRETS = {
    59: [123, 105, 79, 70, 110, 59, 52, 125, 60, 49, 80, 70, 89, 75, 80, 86, 63, 53, 123, 37, 117, 49, 52, 93, 77, 62, 47, 86, 48, 104, 68, 72],
    60: [79, 109, 69, 123, 90, 65, 46, 74, 94, 34, 58, 48, 70, 71, 92, 92, 85, 122, 63, 91, 64, 87, 87],
    61: [44, 55, 47, 42, 70, 40, 34, 114, 76, 74, 50, 111, 120, 97, 75, 76, 94, 102, 43, 69, 49, 120, 118, 80, 64, 78],
}


class SpotifyError(Exception):
    pass


# ---------------------------------------------------------------- http


def http_get(url, headers=None, timeout=30):
    req = urllib.request.Request(url, headers={
        "User-Agent": UA, "Accept": "application/json, text/html, */*",
        "Origin": "https://open.spotify.com", "Referer": "https://open.spotify.com/",
        **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            if r.headers.get("Content-Encoding") == "gzip":
                import gzip
                raw = gzip.decompress(raw)
            return r.status, raw.decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except urllib.error.URLError as e:
        raise SpotifyError("network error: {}".format(e.reason))


# ---------------------------------------------------------------- config


def load_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump(data, f, indent=2)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


# ---------------------------------------------------------------- episode ids


def parse_episode_id(s):
    s = s.strip()
    m = (re.search(r"spotify:episode:([A-Za-z0-9]{22})", s)
         or re.search(r"open\.spotify\.com/(?:[a-z\-]+/)?episode/([A-Za-z0-9]{22})", s)
         or re.fullmatch(r"([A-Za-z0-9]{22})", s))
    if not m:
        raise SpotifyError("not a Spotify episode link, URI or id: {}".format(s))
    return m.group(1)


# ---------------------------------------------------------------- login cookie


def cookie_from_browser(browser):
    """Read sp_dc from a browser profile using yt-dlp's cookie extractor (if installed)."""
    exe = shutil.which("yt-dlp")
    if not exe:
        raise SpotifyError("yt-dlp is not installed, so the cookie cannot be read from the browser. "
                           "Install it (https://github.com/yt-dlp/yt-dlp) or paste the sp_dc cookie manually.")
    tmp = tempfile.NamedTemporaryFile(prefix="spcookies-", suffix=".txt", delete=False)
    tmp.close()
    try:
        subprocess.run([exe, "--no-update", "--cookies-from-browser", browser, "--cookies", tmp.name,
                        "--skip-download", "--playlist-items", "0", "https://open.spotify.com/"],
                       capture_output=True, text=True, timeout=120)
        cj = http.cookiejar.MozillaCookieJar(tmp.name)
        try:
            cj.load(ignore_discard=True, ignore_expires=True)
        except OSError:
            return None
        for c in cj:
            if c.name == "sp_dc" and "spotify.com" in c.domain:
                return c.value
        return None
    finally:
        try:
            os.unlink(tmp.name)
        except OSError:
            pass


def validate_cookie(value):
    value = (value or "").strip()
    if value.lower().startswith("sp_dc="):
        value = value[6:]
    if not re.fullmatch(r"[A-Za-z0-9_\-]{40,}", value):
        raise SpotifyError("that does not look like an sp_dc cookie value")
    return value


# ---------------------------------------------------------------- access token


def load_secrets(cache):
    secrets = dict(BUNDLED_SECRETS)
    fetched_at = cache.get("secrets_fetched_at", 0)
    if time.time() - fetched_at > 86400:
        try:
            st, body = http_get(SECRETS_URL, timeout=10)
            if st == 200:
                cache["secrets"] = json.loads(body)
                cache["secrets_fetched_at"] = time.time()
        except (SpotifyError, ValueError):
            pass
    for k, v in (cache.get("secrets") or {}).items():
        try:
            secrets[int(k)] = v
        except ValueError:
            pass
    return secrets


def totp(ts, secret):
    key = "".join(str(b ^ ((i % 33) + 9)) for i, b in enumerate(secret)).encode()
    h = hmac.new(key, struct.pack(">Q", ts // 30), hashlib.sha1).digest()
    o = h[-1] & 0xF
    code = ((h[o] & 0x7F) << 24) | (h[o + 1] << 16) | (h[o + 2] << 8) | h[o + 3]
    return "{:06d}".format(code % 1000000)


def mint_token(sp_dc, cache):
    st, body = http_get("https://open.spotify.com/api/server-time")
    if st != 200:
        raise SpotifyError("Spotify server-time endpoint returned HTTP {}".format(st))
    ts = int(json.loads(body)["serverTime"])
    secrets = load_secrets(cache)
    last = None
    for ver in sorted(secrets, reverse=True):
        code = totp(ts, secrets[ver])
        url = ("https://open.spotify.com/api/token?reason=init&productType=web-player"
               "&totp={c}&totpVer={v}&totpServer={c}".format(c=code, v=ver))
        st, body = http_get(url, {"Cookie": "sp_dc=" + sp_dc})
        last = (ver, st)
        if st == 200:
            try:
                d = json.loads(body)
            except ValueError:
                continue
            if d.get("accessToken"):
                return d
    raise SpotifyError(
        "token handshake failed for every known secret version (last: v{} HTTP {}). Spotify probably rotated "
        "its TOTP secret. Check {} for an update, or update this script.".format(last[0], last[1], SECRETS_URL))


def get_token(sp_dc, cache, force=False):
    tok = cache.get("token") or {}
    if not force and tok.get("accessToken") and not tok.get("isAnonymous") \
            and tok.get("accessTokenExpirationTimestampMs", 0) / 1000 - time.time() > 120 \
            and tok.get("_cookie_fingerprint") == hashlib.sha256(sp_dc.encode()).hexdigest()[:16]:
        return tok["accessToken"]
    d = mint_token(sp_dc, cache)
    if d.get("isAnonymous"):
        raise SpotifyError("Spotify treated the cookie as logged out. The sp_dc cookie is stale or wrong: "
                           "log into open.spotify.com again and provide a fresh cookie (run with --login).")
    d["_cookie_fingerprint"] = hashlib.sha256(sp_dc.encode()).hexdigest()[:16]
    cache["token"] = d
    return d["accessToken"]


# ---------------------------------------------------------------- spotify data


def fetch_transcript(token, ep_id):
    url = "https://spclient.wg.spotify.com/transcript-read-along/v2/episode/{}?format=json".format(ep_id)
    st, body = http_get(url, {"Authorization": "Bearer " + token, "App-Platform": "WebPlayer"})
    if st == 200:
        return json.loads(body)
    if st == 404:
        return None
    if st in (401, 403):
        raise SpotifyError("auth")  # caller retries with a fresh token
    raise SpotifyError("transcript endpoint returned HTTP {}".format(st))


def fetch_episode_meta(ep_id):
    """Public embed page: name, show, release date, duration. No login needed."""
    try:
        st, html = http_get("https://open.spotify.com/embed/episode/{}".format(ep_id), {"Accept": "text/html"})
    except SpotifyError:
        return {}
    if st != 200:
        return {}
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
    if not m:
        return {}
    try:
        ent = json.loads(m.group(1))["props"]["pageProps"]["state"]["data"]["entity"]
    except (ValueError, KeyError, TypeError):
        return {}
    ms = ent.get("duration") or 0
    iso = ((ent.get("releaseDate") or {}).get("isoString") or "")[:10]
    return {"name": ent.get("name") or ent.get("title"), "show": ent.get("subtitle"),
            "release_date": iso or None, "duration_ms": ms}


# ---------------------------------------------------------------- publisher RSS captions


TRANSCRIPT = "{https://podcastindex.org/namespace/1.0}transcript"
TIMING = re.compile(r"^(?:(\d+):)?(\d{2}):(\d{2})[.,](\d{3})$")


class PublisherError(ValueError):
    pass


def read_public(url):
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password:
        raise PublisherError("Expected a public HTTP(S) URL.")
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "SpotifyTranscriptFetcher/1.1"})
        with urllib.request.urlopen(request, timeout=20) as response:
            limit = 32 * 1024 * 1024
            data = response.read(limit + 1)
        if len(data) > limit:
            raise PublisherError("Publisher response exceeds 32 MiB.")
        return data
    except (OSError, ValueError) as exc:
        raise PublisherError("Could not read {}: {}".format(parts.hostname, exc)) from exc


def normalized(value):
    return " ".join((value or "").split()).casefold()


def discover_feed(show):
    query = urlencode({"media": "podcast", "entity": "podcast", "term": show, "limit": 25})
    try:
        results = json.loads(read_public("https://itunes.apple.com/search?" + query))["results"]
        urls = {row["feedUrl"] for row in results if row.get("feedUrl")
                and normalized(row.get("collectionName")) == normalized(show)}
    except (ValueError, TypeError, KeyError) as exc:
        raise PublisherError("Could not look up the show in Apple Podcasts. Try --feed URL.") from exc
    if len(urls) != 1:
        raise PublisherError("Could not identify one feed for this show. Supply its RSS URL with --feed.")
    return urls.pop()


def release_day(item):
    try:
        date = parsedate_to_datetime(item.findtext("pubDate", ""))
        if date.tzinfo is not None:
            date = date.astimezone(dt.timezone.utc)
        return date.date().isoformat()
    except (ValueError, TypeError, OverflowError):
        return None


def milliseconds(stamp):
    match = TIMING.fullmatch(stamp)
    if not match:
        raise PublisherError("Invalid subtitle timestamp.")
    hours, minutes, seconds, ms = (int(v or 0) for v in match.groups())
    if minutes > 59 or seconds > 59:
        raise PublisherError("Invalid subtitle timestamp.")
    return ((hours * 60 + minutes) * 60 + seconds) * 1000 + ms


def caption_sections(data):
    text = data.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    sections = []
    for block in re.split(r"\n[ \t]*\n", text.strip()):
        lines = block.strip().splitlines()
        if not lines or lines[0].split(maxsplit=1)[0] in ("WEBVTT", "NOTE", "STYLE", "REGION"):
            continue
        if "-->" not in lines[0]:
            lines = lines[1:]  # Optional cue identifier.
        if not lines or "-->" not in lines[0]:
            raise PublisherError("Malformed subtitle cue.")
        bounds = lines[0].split("-->", 1)
        end_token = bounds[1].strip().split()
        if not end_token:
            raise PublisherError("Missing subtitle end time.")
        start = milliseconds(bounds[0].strip())
        end = milliseconds(end_token[0])
        if end <= start:
            raise PublisherError("Invalid subtitle interval.")
        content = " ".join(line.strip() for line in lines[1:]).strip()
        content = re.sub(r"<v(?:\.[^ >]+)*\s+([^>]+)>", r"\1: ", content)
        content = html.unescape(re.sub(r"<[^>]*>", "", content)).strip()
        if content:
            sections.append({"startMs": start, "endMs": end, "text": {"sentence": {"text": content}}})
    if not sections:
        raise PublisherError("The subtitle file contains no cues.")
    return sections


def public_audio_url(url):
    """Each enclosure request, including redirects, must target a public web host."""
    target = urlsplit(url)
    if target.scheme not in ("http", "https") or not target.hostname or target.username or target.password:
        raise PublisherError("The feed enclosure must be a public HTTP(S) audio URL.")
    addresses = socket.getaddrinfo(target.hostname, target.port, type=socket.SOCK_STREAM)
    if not addresses or any(not ipaddress.ip_address(info[4][0]).is_global for info in addresses):
        raise PublisherError("The audio enclosure points to a non-public address.")


class AudioRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        public_audio_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def download_audio(url, path):
    limit = 1024 ** 3
    public_audio_url(url)
    opener = urllib.request.build_opener(AudioRedirect)
    request = urllib.request.Request(url, headers={"User-Agent": "SpotifyTranscriptFetcher/1.1"})
    with opener.open(request, timeout=60) as response, open(path, "wb") as output:
        length = response.headers.get("Content-Length")
        if length is not None and int(length) > limit:
            raise PublisherError("The audio enclosure exceeds 1 GiB.")
        while True:
            chunk = response.read(1024 * 1024)
            if not chunk:
                break
            if output.tell() + len(chunk) > limit:
                raise PublisherError("The audio enclosure exceeds 1 GiB.")
            output.write(chunk)
        if not output.tell() or (length is not None and output.tell() != int(length)):
            raise PublisherError("The audio download is empty or incomplete.")


def local_model():
    explicit = os.environ.get("SPOTIFY_TRANSCRIPT_MLX_MODEL")
    if explicit:
        path = Path(explicit).expanduser()
    else:
        base = os.environ.get("HF_HOME") or os.path.expanduser("~/.cache/huggingface")
        cache = Path(os.environ.get("HF_HUB_CACHE") or os.path.join(base, "hub"))
        model = cache / "models--mlx-community--whisper-large-v3-turbo"
        try:
            revision = (model / "refs" / "main").read_text().strip()
        except OSError:
            return None
        path = model / "snapshots" / revision
    if (path / "config.json").is_file() and any(path.glob("*.safetensors")):
        return path.resolve()
    return None


def local_transcription(audio_url):
    engine, ffmpeg, model = shutil.which("mlx_whisper"), shutil.which("ffmpeg"), local_model()
    if not all((engine, ffmpeg, model)):
        return None
    print("No publisher captions. Transcribing public audio locally with mlx-whisper.", file=sys.stderr, flush=True)
    try:
        with tempfile.TemporaryDirectory(prefix="spotify-transcript-") as folder:
            audio, wav = Path(folder) / "audio", Path(folder) / "audio.wav"
            download_audio(audio_url, audio)
            subprocess.run([ffmpeg, "-nostdin", "-v", "error", "-protocol_whitelist", "file",
                            "-format_whitelist", "mp3,mov,aac,ogg,flac,wav,matroska,webm",
                            "-i", str(audio), "-vn", "-ac", "1", "-ar", "16000", str(wav)], check=True)
            with wave.open(str(wav), "rb") as pcm:
                duration_ms = round(pcm.getnframes() * 1000 / pcm.getframerate())
            subprocess.run([engine, str(wav), "--model", str(model), "--output-dir", folder,
                            "--output-name", "local", "--output-format", "srt", "--verbose", "False",
                            "--condition-on-previous-text", "False"], check=True,
                           env=dict(os.environ, HF_HUB_OFFLINE="1"))
            cues = caption_sections((Path(folder) / "local.srt").read_bytes())
    except (OSError, ValueError, EOFError, wave.Error, subprocess.CalledProcessError) as exc:
        raise SpotifyError("Could not transcribe the publisher audio locally: {}".format(exc)) from exc
    return {"source": audio_url, "generatedBy": "mlx-whisper", "durationMs": duration_ms, "section": cues}


def from_feed(meta, feed_url=None, guid=None, captions_only=False):
    if not guid and not all(meta.get(key) for key in ("show", "name", "release_date")):
        raise PublisherError("Spotify episode metadata unavailable. Use --feed URL --episode-guid GUID.")
    url = feed_url or discover_feed(meta["show"])
    try:
        channel = ET.fromstring(read_public(url)).find("channel")
    except ET.ParseError as exc:
        raise PublisherError("The publisher feed is not valid RSS XML.") from exc
    if channel is None:
        raise PublisherError("The feed contains no RSS channel.")
    show = channel.findtext("title")
    items = channel.findall("item")
    if guid:
        matches = [item for item in items if item.findtext("guid") == guid]
    else:
        if normalized(show) != normalized(meta["show"]):
            raise PublisherError("The feed show title differs from the Spotify show.")
        matches = [item for item in items if normalized(item.findtext("title")) == normalized(meta["name"])
                   and release_day(item) == meta["release_date"]]
    if len(matches) != 1:
        raise PublisherError("Found {} matching RSS episodes. Use --feed URL --episode-guid GUID.".format(len(matches)))
    episode = matches[0]
    metadata = dict(meta, name=episode.findtext("title") or guid, show=show,
                    release_date=release_day(episode))
    last_error = None
    for tag in episode.findall(TRANSCRIPT):
        mime = tag.get("type", "").split(";", 1)[0].strip().lower()
        if not tag.get("url") or mime not in ("text/vtt", "application/x-subrip", "application/srt", "text/srt"):
            continue
        source = urljoin(url, tag.get("url"))
        try:
            sections = caption_sections(read_public(source))
        except (PublisherError, UnicodeError) as exc:
            last_error = exc
            continue
        return {"section": sections, "source": source, "language": tag.get("language") or channel.findtext("language")}, metadata
    if not captions_only:
        for enclosure in episode.findall("enclosure"):
            if enclosure.get("type", "").lower().startswith("audio/") and enclosure.get("url"):
                generated = local_transcription(urljoin(url, enclosure.get("url")))
                if generated:
                    metadata["duration_ms"] = generated.get("durationMs")
                    return generated, metadata
                metadata["needs_local_engine"] = True
                break
    if last_error:
        raise PublisherError("Could not read the published subtitles: {}".format(last_error))
    return None, metadata


# ---------------------------------------------------------------- transcript model


def fmt_clock(ms, srt=False):
    s, msec = divmod(int(ms), 1000)
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    if srt:
        return "{:02d}:{:02d}:{:02d},{:03d}".format(h, m, sec, msec)
    return "{}:{:02d}:{:02d}".format(h, m, sec) if h else "{}:{:02d}".format(m, sec)


def iter_events(tr):
    """Yield ('chapter', ms, title) | ('speaker', ms, label) | ('sentence', ms, text)."""
    for sec in tr.get("section", []):
        if "title" in sec:
            t = ((sec.get("title") or {}).get("title") or "").strip()
            if not t:
                continue
            if re.fullmatch(r"Speaker \d+", t):
                yield "speaker", sec.get("startMs", 0), t
            else:
                yield "chapter", sec.get("startMs", 0), t
        elif "text" in sec:
            sent = (sec.get("text") or {}).get("sentence") or {}
            txt = (sent.get("text") or "").strip()
            if txt:
                yield "sentence", sent.get("startMs", sec.get("startMs", 0)), txt


def paragraphs(tr, max_chars=700):
    """Group sentences into paragraphs. Yields ('chapter', title) or ('para', start_ms, speaker, text)."""
    buf, start, speaker = [], None, None

    def flush():
        nonlocal buf, start
        if buf:
            yield_val = ("para", start, speaker, " ".join(buf))
            buf, start = [], None
            return yield_val
        return None

    for kind, ms, val in iter_events(tr):
        if kind == "chapter":
            p = flush()
            if p:
                yield p
            yield ("chapter", val)
        elif kind == "speaker":
            if val != speaker:
                p = flush()
                if p:
                    yield p
                speaker = val
        else:
            if start is None:
                start = ms
            buf.append(val)
            if sum(len(b) for b in buf) > max_chars:
                p = flush()
                if p:
                    yield p
    p = flush()
    if p:
        yield p


def render_md(tr, meta, ep_id, timestamps):
    title = meta.get("name") or tr.get("episodeName") or ep_id
    show = meta.get("show") or tr.get("showName") or ""
    url = "https://open.spotify.com/episode/" + ep_id if ep_id else tr["source"]
    out = ["# " + title, ""]
    if show:
        out.append("**Show:** " + show)
    if meta.get("release_date"):
        out.append("**Date:** " + meta["release_date"])
    if meta.get("duration_ms"):
        out.append("**Duration:** " + fmt_clock(meta["duration_ms"]))
    credit = ("Transcribed locally with mlx-whisper from publisher audio: " + tr["source"] if tr.get("generatedBy") else
              "Publisher transcript: " + tr["source"] if tr.get("source") else
              "Transcript generated automatically by Spotify. Accuracy may vary.")
    out += ["**URL:** " + url, "", credit, "", "---", ""]
    for item in paragraphs(tr):
        if item[0] == "chapter":
            out += ["## " + item[1], ""]
        else:
            _, start, speaker, text = item
            prefix = ("[{}] ".format(fmt_clock(start)) if timestamps else "")
            if speaker:
                prefix += "**{}:** ".format(speaker)
            out += [prefix + text, ""]
    return "\n".join(out).rstrip() + "\n"


def render_txt(tr, meta, ep_id, timestamps):
    title = meta.get("name") or tr.get("episodeName") or ep_id
    show = meta.get("show") or tr.get("showName") or ""
    url = "https://open.spotify.com/episode/" + ep_id if ep_id else tr["source"]
    out = [title, (show + " | " if show else "") + url, ""]
    if tr.get("generatedBy"):
        out += ["Transcribed locally with mlx-whisper from publisher audio: " + tr["source"], ""]
    for item in paragraphs(tr):
        if item[0] == "chapter":
            out += ["", item[1].upper(), ""]
        else:
            _, start, speaker, text = item
            prefix = ("[{}] ".format(fmt_clock(start)) if timestamps else "")
            if speaker:
                prefix += speaker + ": "
            out += [prefix + text, ""]
    return "\n".join(out).rstrip() + "\n"


def render_srt(tr, meta, ep_id, timestamps=False):
    if tr.get("source"):
        out = []
        for index, cue in enumerate(tr["section"], 1):
            out += [str(index), "{} --> {}".format(fmt_clock(cue["startMs"], srt=True),
                                                    fmt_clock(cue["endMs"], srt=True)),
                    cue["text"]["sentence"]["text"], ""]
        return "\n".join(out)
    events = [(ms, text, kind) for kind, ms, text in iter_events(tr)]
    sentences = []
    speaker = None
    for ms, text, kind in events:
        if kind == "speaker":
            speaker = text
        elif kind == "sentence":
            sentences.append((ms, speaker, text))
    out = []
    for i, (ms, spk, text) in enumerate(sentences):
        end = sentences[i + 1][0] if i + 1 < len(sentences) else ms + 3000
        end = max(end, ms + 500)
        line = ("{}: ".format(spk) if spk else "") + text
        out += [str(i + 1), "{} --> {}".format(fmt_clock(ms, srt=True), fmt_clock(end, srt=True)), line, ""]
    return "\n".join(out)


RENDERERS = {"md": render_md, "txt": render_txt, "srt": render_srt}


def sanitize_filename(name, limit=120):
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', " ", name)
    name = re.sub(r"\s+", " ", name).strip(" .")
    return name[:limit] or "episode"


def unique_path(path):
    base, ext = os.path.splitext(path)
    n, cand = 2, path
    while os.path.exists(cand):
        cand = "{} ({}){}".format(base, n, ext)
        n += 1
    return cand


# ---------------------------------------------------------------- top-level fetch


def spotify_transcript(ep_id, sp_dc, cache):
    token = get_token(sp_dc, cache)
    try:
        tr = fetch_transcript(token, ep_id)
    except SpotifyError as e:
        if str(e) != "auth":
            raise
        token = get_token(sp_dc, cache, force=True)
        tr = fetch_transcript(token, ep_id)
    return tr


def fetch_episode(ep_input, sp_dc, out_dir, fmt, timestamps, cache, feed=None, guid=None, captions_only=False):
    ep_id = None if guid else parse_episode_id(ep_input)
    meta = fetch_episode_meta(ep_id) if ep_id else {}
    try:
        tr, meta = from_feed(meta, feed, guid, captions_only)
    except PublisherError as exc:
        if feed or not sp_dc:
            raise SpotifyError(str(exc)) from exc
        tr = None
    reason = "No WebVTT or SRT transcript is published in this episode's RSS entry"
    if meta.get("needs_local_engine"):
        reason += ". For local transcription on Apple Silicon, install ffmpeg and mlx-whisper and cache its model (see README)."
    if tr is None and sp_dc and not feed:
        tr = spotify_transcript(ep_id, sp_dc, cache)
        reason = "No transcript available from the publisher or Spotify"
    title = meta.get("name") or (tr or {}).get("episodeName") or ep_id
    show = meta.get("show") or (tr or {}).get("showName") or ""
    if tr is None:
        return {"ok": False, "title": title, "show": show,
                "reason": reason}
    if fmt == "json":
        content = json.dumps(tr, ensure_ascii=False, indent=1)
    else:
        content = RENDERERS[fmt](tr, meta, ep_id, timestamps)
    stem = sanitize_filename((show + " - " if show else "") + title)
    if tr.get("generatedBy"):
        stem += " (local transcription)"
    fname = stem + "." + fmt
    path = unique_path(os.path.join(out_dir, fname))
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)
    words = sum(len(t.split()) for k, _, t in iter_events(tr) if k == "sentence")
    return {"ok": True, "path": path, "title": title, "show": show, "words": words,
            "language": tr.get("language"), "duration": fmt_clock(meta.get("duration_ms", 0)) if meta.get("duration_ms") else None}


# ---------------------------------------------------------------- interactive


def ask(prompt, default=None):
    suffix = " [{}]".format(default) if default not in (None, "") else ""
    try:
        val = input("{}{}: ".format(prompt, suffix)).strip()
    except EOFError:
        val = ""
    return val or (default or "")


def interactive_login(config):
    print()
    print("Spotify login is required (a free account works). The script needs the 'sp_dc' cookie")
    print("of a browser where you are logged into open.spotify.com. Two ways to provide it:")
    print("  1) Read it from your browser automatically (requires yt-dlp to be installed)")
    print("  2) Paste it yourself: open open.spotify.com, log in, open Developer Tools")
    print("     (F12 / Cmd+Opt+I) > Application (Chrome) or Storage (Firefox) > Cookies >")
    print("     https://open.spotify.com > copy the Value of 'sp_dc'")
    while True:
        choice = ask("Choose 1 or 2", "2" if not shutil.which("yt-dlp") else "1")
        if choice == "1":
            browser = ask("Browser ({})".format("/".join(BROWSERS)), config.get("browser", "chrome")).lower()
            try:
                val = cookie_from_browser(browser)
            except SpotifyError as e:
                print("  " + str(e))
                continue
            if not val:
                print("  No Spotify login found in {}. Are you logged into open.spotify.com there?".format(browser))
                continue
            config["browser"] = browser
            print("  Found the Spotify login in {}.".format(browser))
            return val
        if choice == "2":
            try:
                return validate_cookie(getpass.getpass("Paste sp_dc cookie (input hidden): "))
            except SpotifyError as e:
                print("  " + str(e))
                continue


def run_interactive(args):
    print("=" * 60)
    print("  Spotify Transcript Fetcher v{}".format(__version__))
    print("  Saves episode transcripts as md / txt / srt / json")
    print("=" * 60)
    config = load_json(CONFIG_FILE, {})
    cache = load_json(CACHE_FILE, {})

    sp_dc = config.get("sp_dc")
    if args.login:
        sp_dc = interactive_login(config)
        try:
            get_token(sp_dc, cache, force=True)
        except SpotifyError as e:
            print("\nLogin check failed: {}. Continuing with publisher transcripts.".format(e))
            sp_dc = None
        else:
            print("  Login OK.")
            if ask("Remember this login on this computer? (y/n)", "y").lower().startswith("y"):
                config["sp_dc"] = sp_dc
                save_json(CONFIG_FILE, config)
                print("  Saved to {} (readable only by you).".format(CONFIG_FILE))

    print()
    print("Paste Spotify episode links, one per line. Empty line to start downloading.")
    links = []
    while True:
        line = ask("Episode link" if not links else "Another link (or Enter)")
        if not line:
            if links:
                break
            continue
        try:
            parse_episode_id(line)
            links.append(line)
        except SpotifyError as e:
            print("  " + str(e))

    default_dir = config.get("out_dir") or os.path.join(os.path.expanduser("~"), "Downloads")
    out_dir = os.path.expanduser(ask("Save to folder", default_dir))
    if not os.path.isdir(out_dir):
        try:
            os.makedirs(out_dir, exist_ok=True)
        except OSError:
            print("  Cannot create {}. Using Downloads instead.".format(out_dir))
            out_dir = os.path.join(os.path.expanduser("~"), "Downloads")
    fmt = ask("Format (md = Markdown, txt = plain text, srt = subtitles, json = raw)", config.get("format", "md")).lower()
    if fmt not in FORMATS:
        print("  Unknown format, using md.")
        fmt = "md"
    timestamps = fmt in ("md", "txt") and ask("Add [m:ss] timestamps to each paragraph? (y/n)", "n").lower().startswith("y")
    config["out_dir"], config["format"] = out_dir, fmt
    save_json(CONFIG_FILE, config)

    print()
    failures = 0
    for link in links:
        try:
            r = fetch_episode(link, sp_dc, out_dir, fmt, timestamps, cache, feed=args.feed, captions_only=args.captions_only)
        except SpotifyError as e:
            failures += 1
            print("FAILED  {}\n        {}".format(link, e))
            continue
        finally:
            if cache:
                save_json(CACHE_FILE, cache)
        if r["ok"]:
            print("SAVED   {}".format(r["path"]))
            print("        {} | {} | {} words".format(r["show"], r.get("duration") or "?", r["words"]))
        else:
            failures += 1
            print("SKIPPED {} ({}): {}".format(r["title"], r["show"], r["reason"]))
    print()
    print("Done. {} saved, {} failed.".format(len(links) - failures, failures))
    input("Press Enter to close.")
    return 1 if failures else 0


# ---------------------------------------------------------------- cli


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="spotify_transcript", description="Download Spotify podcast episode transcripts.",
        epilog="Run without arguments for an interactive, question-driven session.")
    ap.add_argument("episodes", nargs="*", help="episode links, spotify:episode: URIs or 22-char ids")
    ap.add_argument("-o", "--out", help="output folder (default: ~/Downloads, or the remembered folder)")
    ap.add_argument("-f", "--format", choices=FORMATS, help="md (default), txt, srt or json")
    ap.add_argument("-t", "--timestamps", action="store_true", help="prefix paragraphs with [m:ss] (md/txt)")
    ap.add_argument("--captions-only", action="store_true", help="skip local speech transcription")
    ap.add_argument("--feed", help="publisher RSS URL (otherwise discover the show via Apple Podcasts)")
    ap.add_argument("--episode-guid", help="select this exact RSS item GUID with --feed instead of a Spotify link")
    ap.add_argument("--cookie", help="sp_dc cookie value (otherwise the remembered one is used)")
    ap.add_argument("--browser", choices=BROWSERS, help="read the sp_dc cookie from this browser (needs yt-dlp)")
    ap.add_argument("--login", action="store_true", help="interactive: ask for the login again")
    ap.add_argument("--forget", action="store_true", help="delete the remembered login and settings, then exit")
    ap.add_argument("--version", action="version", version="%(prog)s " + __version__)
    args = ap.parse_args(argv)

    if args.forget:
        for p in (CONFIG_FILE, CACHE_FILE):
            try:
                os.unlink(p)
            except OSError:
                pass
        print("Forgot login and settings.")
        return 0

    if args.episode_guid and (not args.feed or args.episodes):
        ap.error("--episode-guid requires --feed and takes the place of a Spotify episode link")
    if not args.episodes and not args.episode_guid:
        return run_interactive(args)

    config = load_json(CONFIG_FILE, {})
    cache = load_json(CACHE_FILE, {})
    try:
        if args.cookie:
            sp_dc = validate_cookie(args.cookie)
        elif args.browser:
            sp_dc = cookie_from_browser(args.browser)
            if not sp_dc:
                raise SpotifyError("no Spotify login found in {}".format(args.browser))
        elif config.get("sp_dc"):
            sp_dc = config["sp_dc"]
        elif os.environ.get("SPOTIFY_SP_DC"):
            sp_dc = validate_cookie(os.environ["SPOTIFY_SP_DC"])
        else:
            sp_dc = None
    except SpotifyError as e:
        print("ERROR: {}".format(e), file=sys.stderr)
        return 1

    out_dir = os.path.expanduser(args.out or config.get("out_dir") or os.path.join("~", "Downloads"))
    os.makedirs(out_dir, exist_ok=True)
    fmt = args.format or config.get("format") or "md"
    rc = 0
    for link in args.episodes or [args.episode_guid]:
        try:
            r = fetch_episode(link, sp_dc, out_dir, fmt, args.timestamps, cache, args.feed, args.episode_guid, args.captions_only)
        except SpotifyError as e:
            print("ERROR: {}: {}".format(link, e), file=sys.stderr)
            rc = 1
            continue
        finally:
            if cache:
                save_json(CACHE_FILE, cache)
        if r["ok"]:
            print("Saved: {}".format(r["path"]))
            print("  {} | {} | {} words | {}".format(r["show"], r.get("duration") or "?", r["words"], r.get("language") or "?"))
        else:
            print("No transcript: {} ({}) - {}".format(r["title"], r["show"], r["reason"]))
            rc = 2 if rc == 0 else rc
    return rc


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print()
        sys.exit(130)
