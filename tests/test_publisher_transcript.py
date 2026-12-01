import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import spotify_transcript as st

EP = "A" * 22
FEED = "https://publisher.example/feed"
VTT = "https://publisher.example/episode.vtt"
META = {"name": "Episode one", "show": "My show", "release_date": "2026-11-30"}
ITEM = """<item><title>Episode one</title><guid>first</guid><pubDate>Mon, 30 Nov 2026 10:30:00 +0000</pubDate>
<podcast:transcript type="text/vtt" url="{}" /></item>""".format(VTT)


def feed(items):
    return """<rss xmlns:podcast="https://podcastindex.org/namespace/1.0"><channel>
    <title>My show</title><language>en</language>{}</channel></rss>""".format(items)


class PublisherTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.out = Path(self.directory.name)
        self.rss = feed(ITEM)
        self.calls = []
        self.alternate = None
        self.captions = ("WEBVTT\n\nNOTE transcription\n\n1\n00:00.400 --> 00:01.560 align:start\n"
                         "<v Host>Hello &amp; welcome.\n\n00:05.000 --> 00:06.200\nBye.\n")

        def get(url):
            self.calls.append(url)
            if url == FEED:
                return self.rss.encode()
            if self.alternate is not None and url == VTT + "?backup":
                return self.alternate.encode()
            if url == VTT:
                return self.captions.encode()
            if url.startswith("https://itunes.apple.com/search?"):
                return json.dumps({"results": [{"collectionName": "My show", "feedUrl": FEED}]}).encode()
            self.fail("Unexpected public request: " + url)
        self.enter(patch.object(st, "read_public", side_effect=get))
        self.enter(patch.object(st, "fetch_episode_meta", return_value=dict(META)))
        self.enter(patch.object(st, "CONFIG_FILE", str(self.out / "prefs.json")))
        self.enter(patch.object(st, "CACHE_FILE", str(self.out / "cache.json")))
        self.enter(patch.dict("os.environ", {"SPOTIFY_SP_DC": ""}))
        self.enter(patch.object(st, "get_token", side_effect=AssertionError("unexpected login")))

    def enter(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def test_normal_spotify_url_no_login_preserves_caption_boundaries(self):
        with patch("builtins.print"):
            self.assertEqual(st.main(["https://open.spotify.com/episode/" + EP, "-o", str(self.out), "-f", "srt"]), 0)
        srt = (self.out / "My show - Episode one.srt").read_text()
        self.assertIn("00:00:00,400 --> 00:00:01,560\nHost: Hello & welcome.", srt)
        self.assertIn("00:00:05,000 --> 00:00:06,200", srt)

    def test_explicit_feed_guid_without_spotify(self):
        with patch.object(st, "fetch_episode_meta", side_effect=AssertionError("unexpected catalog request")):
            self.assertEqual(st.main(["--feed", FEED, "--episode-guid", "first", "-o", str(self.out)]), 0)
        self.assertEqual(self.calls, [FEED, VTT])
        output = (self.out / "My show - Episode one.md").read_text()
        self.assertIn(VTT, output)
        self.assertNotIn("generated automatically by Spotify", output)

    def test_refuses_another_air_date_or_ambiguous_match(self):
        for items in (ITEM.replace("30 Nov", "29 Nov"), ITEM + ITEM.replace("first", "second")):
            with self.subTest(items=items):
                self.rss = feed(items)
                self.assertNotEqual(st.main([EP, "--feed", FEED, "-o", str(self.out)]), 0)
                self.assertNotIn(VTT, self.calls)
                self.assertFalse(list(self.out.glob("*.md")))

    def test_interactive_without_credentials(self):
        with patch("builtins.input", side_effect=[EP, "", str(self.out), "md", "n", ""]), patch("builtins.print"):
            self.assertEqual(st.main([]), 0)
        self.assertTrue((self.out / "My show - Episode one.md").exists())

    def test_rejected_interactive_login_can_still_get_publisher_transcript(self):
        with patch.object(st, "interactive_login", return_value="rejected"), \
             patch.object(st, "get_token", side_effect=st.SpotifyError("HTTP 401")), \
             patch("builtins.input", side_effect=[EP, "", str(self.out), "md", "n", ""]), patch("builtins.print"):
            self.assertEqual(st.main(["--login"]), 0)
        self.assertTrue((self.out / "My show - Episode one.md").exists())
        self.assertNotIn("sp_dc", json.loads((self.out / "prefs.json").read_text()))

    def test_missing_subtitles_is_a_skip(self):
        self.rss = feed(ITEM.replace('type="text/vtt"', 'type="text/html"'))
        self.assertEqual(st.main(["--feed", FEED, "--episode-guid", "first", "-o", str(self.out)]), 2)
        self.assertEqual(self.calls, [FEED])

    def test_srt_bom_and_crlf(self):
        self.rss = self.rss.replace("text/vtt", "application/x-subrip")
        self.captions = "\ufeff1\r\n00:00:01,100 --> 00:00:01,810\r\nFirst.\r\n"
        self.assertEqual(st.main([EP, "-o", str(self.out), "-f", "srt"]), 0)
        self.assertIn("00:00:01,100 --> 00:00:01,810", next(self.out.glob("*.srt")).read_text())

    def test_empty_first_file_tries_alternative_and_all_empty_returns_error(self):
        self.rss = feed(ITEM.replace("</item>", '<podcast:transcript type="text/vtt" url="'
                                    + VTT + '?backup" /></item>'))
        self.alternate, self.captions = self.captions.replace("\n\n1\n", "\n\n\n1\n"), "   \n"
        self.assertEqual(st.main([EP, "-o", str(self.out)]), 0)
        self.assertTrue(next(self.out.glob("*.md")).exists())
        self.alternate = ""
        self.assertEqual(st.main([EP, "-o", str(self.out)]), 1)
        self.assertEqual(len(list(self.out.glob("*.md"))), 1)

    def test_standalone_script(self):
        script = self.out / "spotify_transcript.py"
        shutil.copyfile(st.__file__, script)
        run = subprocess.run([sys.executable, "-I", str(script), "--version"], cwd=self.out,
                             capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)

    def test_public_audio_uses_local_engine_only_after_captions(self):
        audio = "https://publisher.example/episode.mp3"
        enclosure = '<enclosure type="audio/mpeg" url="{}"/>'.format(audio)
        with patch.object(st, "local_transcription", create=True) as local:
            self.rss = feed(ITEM.replace("</item>", enclosure + "</item>"))
            self.assertEqual(st.main([EP, "-o", str(self.out)]), 0)
            local.assert_not_called()
            self.rss = self.rss.replace("text/vtt", "text/html")
            local.return_value = {"section": st.caption_sections(self.captions.encode()),
                                  "source": audio, "generatedBy": "mlx-whisper"}
            self.assertEqual(st.main([EP, "-o", str(self.out)]), 0)
            local.assert_called_once_with(audio)
        generated = next(self.out.glob("*local transcription*.md")).read_text()
        self.assertIn("Transcribed locally", generated)
        self.assertIn(audio, generated)
        self.assertNotIn("Publisher transcript:", generated)

    def test_captions_only_skips_audio(self):
        enclosure = '<enclosure type="audio/mpeg" url="https://publisher.example/episode.mp3"/>'
        self.rss = feed(ITEM.replace("text/vtt", "text/html").replace("</item>", enclosure + "</item>"))
        with patch.object(st, "local_transcription", create=True, side_effect=AssertionError("unexpected engine")):
            self.assertEqual(st.main([EP, "--captions-only", "-o", str(self.out)]), 2)

    def test_missing_local_model_names_the_optional_setup(self):
        self.rss = feed(ITEM.replace("text/vtt", "text/html").replace("</item>",
                        '<enclosure type="audio/mpeg" url="https://publisher.example/podcast.mp3"/></item>'))
        with patch.object(st, "local_model", return_value=None), patch.object(st, "download_audio") as download:
            result = st.fetch_episode(EP, None, str(self.out), "md", False, {})
        self.assertFalse(result["ok"])
        self.assertIn("mlx-whisper", result["reason"])
        download.assert_not_called()

    def test_generated_text_and_json_explain_origin(self):
        enclosure = '<enclosure type="audio/mpeg" url="https://publisher.example/episode.mp3"/>'
        self.rss = feed(ITEM.replace("text/vtt", "text/html").replace("</item>", enclosure + "</item>"))
        generated = {"section": st.caption_sections(self.captions.encode()),
                     "source": "https://publisher.example/episode.mp3", "generatedBy": "mlx-whisper"}
        with patch.object(st, "local_transcription", return_value=generated):
            for fmt in ("txt", "srt", "json"):
                self.assertEqual(st.main([EP, "-o", str(self.out), "-f", fmt]), 0)
        self.assertIn("Transcribed locally", next(self.out.glob("*local transcription*.txt")).read_text())
        self.assertIn("00:00:00,400 --> 00:00:01,560", next(self.out.glob("*local transcription*.srt")).read_text())
        data = json.loads(next(self.out.glob("*local transcription*.json")).read_text())
        self.assertEqual(data["generatedBy"], "mlx-whisper")
        self.assertEqual(data["source"], generated["source"])

    def test_audio_enclosure_and_redirect_require_public_web_hosts(self):
        with self.assertRaises(st.PublisherError):
            st.public_audio_url("file:///etc/hosts")
        with self.assertRaises(st.PublisherError):
            st.AudioRedirect().redirect_request(None, None, 302, "", {}, "http://127.0.0.1/audio")

    def test_local_engine_error_reaches_existing_users_with_saved_login(self):
        self.rss = feed(ITEM.replace("text/vtt", "text/html").replace("</item>",
                        '<enclosure type="audio/mpeg" url="https://publisher.example/podcast.mp3"/></item>'))
        with patch.object(st, "download_audio", side_effect=OSError("Audio server unavailable")), \
             patch.object(st, "local_model", return_value=self.out), patch("shutil.which", return_value="/bin/false"):
            with self.assertRaisesRegex(st.SpotifyError, "Audio server unavailable"):
                st.fetch_episode(EP, "saved", str(self.out), "md", False, {})

    def test_local_duration_uses_decoded_audio_including_trailing_silence(self):
        import wave
        audio = '<enclosure type="audio/mpeg" url="https://publisher.example/episode.mp3"/>'
        self.rss = feed(ITEM.replace("text/vtt", "text/html").replace("</item>", audio + "</item>"))
        def run(args, **kwargs):
            if args[0] == "ffmpeg":
                with wave.open(args[-1], "wb") as wav:
                    wav.setparams((1, 2, 16000, 0, "NONE", ""))
                    wav.writeframes(bytes(2 * 16000 * 8))
            else:
                folder = Path(args[args.index("--output-dir") + 1])
                (folder / "local.srt").write_text("1\n00:00:00,000 --> 00:00:05,000\nSome words.\n")
        with patch.object(st, "fetch_episode_meta", return_value=dict(META, duration_ms=99000)), \
             patch.object(st, "download_audio"), patch.object(st, "local_model", return_value=self.out), \
             patch("shutil.which", side_effect=lambda exe: exe), patch("subprocess.run", side_effect=run):
            result = st.fetch_episode(EP, None, str(self.out), "md", False, {})
        self.assertEqual(result["duration"], "0:08")
        self.assertIn("**Duration:** 0:08", Path(result["path"]).read_text())
