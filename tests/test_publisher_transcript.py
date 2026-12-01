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
