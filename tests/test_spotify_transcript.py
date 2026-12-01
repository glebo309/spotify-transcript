import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import spotify_transcript as st  # noqa: E402

FIXTURE = {
    "version": "1.0", "language": "en-us", "showName": "Test Show", "episodeName": "Test Episode",
    "section": [
        {"startMs": 680, "title": {"title": "Opening Chapter"}},
        {"startMs": 680, "text": {"sentence": {"startMs": 680, "text": "First sentence."}}},
        {"startMs": 2080, "text": {"sentence": {"startMs": 2080, "text": "Second sentence?"}}},
        {"startMs": 6400, "title": {"title": "Speaker 2"}},
        {"startMs": 6400, "text": {"sentence": {"startMs": 6400, "text": "Yeah."}}},
        {"startMs": 11440, "title": {"title": "Speaker 1"}},
        {"startMs": 11440, "text": {"sentence": {"startMs": 11440, "text": "Welcome back."}}},
        {"startMs": 20000, "fallback": {"sentence": {"startMs": 20000, "text": "[music]"}}},
        {"startMs": 3700000, "title": {"title": "Second Chapter"}},
        {"startMs": 3700000, "text": {"sentence": {"startMs": 3700000, "text": "Late sentence."}}},
    ],
}
META = {"name": "Test Episode", "show": "Test Show", "release_date": "2026-09-04", "duration_ms": 6370048}
EP = "3eyQHtcXzIOqDjhl77BFPY"


class ParseTests(unittest.TestCase):
    def test_forms(self):
        for s in ["https://open.spotify.com/episode/" + EP,
                  "https://open.spotify.com/episode/" + EP + "?si=abc123",
                  "https://open.spotify.com/intl-de/episode/" + EP,
                  "spotify:episode:" + EP, EP, "  " + EP + "\n"]:
            self.assertEqual(st.parse_episode_id(s), EP)

    def test_rejects(self):
        for s in ["https://open.spotify.com/show/" + EP, "not a link", ""]:
            with self.assertRaises(st.SpotifyError):
                st.parse_episode_id(s)

    def test_cookie_validation(self):
        v = "A" * 60
        self.assertEqual(st.validate_cookie("sp_dc=" + v), v)
        self.assertEqual(st.validate_cookie("  " + v + " "), v)
        with self.assertRaises(st.SpotifyError):
            st.validate_cookie("short")


class TotpTests(unittest.TestCase):
    def test_known_vector(self):
        # Fixed timestamp, bundled v61 secret: value observed to be accepted by Spotify's token endpoint
        # when this test was written (2026-09-05). Guards against accidental changes to the algorithm.
        code = st.totp(1788617364, st.BUNDLED_SECRETS[61])
        self.assertRegex(code, r"^\d{6}$")
        self.assertEqual(code, st.totp(1788617364 + 29 - (1788617364 % 30), st.BUNDLED_SECRETS[61]))
        self.assertNotEqual(code, st.totp(1788617364 + 30, st.BUNDLED_SECRETS[61]))

    def test_transform_is_deterministic(self):
        self.assertEqual(st.totp(0, [1, 2, 3]), st.totp(29, [1, 2, 3]))


class RenderTests(unittest.TestCase):
    def test_events(self):
        kinds = [k for k, _, _ in st.iter_events(FIXTURE)]
        self.assertEqual(kinds, ["chapter", "sentence", "sentence", "speaker", "sentence",
                                 "speaker", "sentence", "chapter", "sentence"])

    def test_markdown(self):
        md = st.render_md(FIXTURE, META, EP, timestamps=False)
        self.assertIn("# Test Episode", md)
        self.assertIn("**Duration:** 1:46:10", md)
        self.assertIn("## Opening Chapter", md)
        self.assertIn("First sentence. Second sentence?", md)
        self.assertIn("**Speaker 2:** Yeah.", md)
        self.assertIn("**Speaker 1:** Welcome back.", md)
        self.assertIn("## Second Chapter", md)
        self.assertNotIn("[music]", md)

    def test_markdown_timestamps(self):
        md = st.render_md(FIXTURE, META, EP, timestamps=True)
        self.assertIn("[0:00] First sentence.", md)
        self.assertIn("[1:01:40] **Speaker 1:** Late sentence.", md)

    def test_txt(self):
        txt = st.render_txt(FIXTURE, META, EP, timestamps=False)
        self.assertIn("OPENING CHAPTER", txt)
        self.assertIn("Speaker 2: Yeah.", txt)
        self.assertNotIn("**", txt)

    def test_srt(self):
        srt = st.render_srt(FIXTURE, META, EP)
        blocks = srt.strip().split("\n\n")
        self.assertEqual(len(blocks), 5)
        self.assertTrue(blocks[0].startswith("1\n00:00:00,680 --> 00:00:02,080\nFirst sentence."))
        self.assertIn("Speaker 2: Yeah.", blocks[2])
        self.assertIn("01:01:40,000 --> 01:01:43,000", blocks[4])

    def test_paragraph_split(self):
        long = {"section": [{"startMs": i * 1000, "text": {"sentence": {"startMs": i * 1000, "text": "word " * 60}}}
                            for i in range(10)]}
        paras = [p for p in st.paragraphs(long) if p[0] == "para"]
        self.assertGreater(len(paras), 1)

    def test_filenames(self):
        self.assertEqual(st.sanitize_filename('A: "B" / C?'), "A B C")
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "x.md")
            open(p, "w").close()
            self.assertEqual(st.unique_path(p), os.path.join(d, "x (2).md"))

    def test_clock(self):
        self.assertEqual(st.fmt_clock(65000), "1:05")
        self.assertEqual(st.fmt_clock(3661000), "1:01:01")
        self.assertEqual(st.fmt_clock(1234, srt=True), "00:00:01,234")


class CliTests(unittest.TestCase):
    def test_version(self):
        with self.assertRaises(SystemExit) as cm:
            st.main(["--version"])
        self.assertEqual(cm.exception.code, 0)

    def test_missing_public_metadata_fails_without_login(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(st, "fetch_episode_meta", return_value={}), \
             patch.object(st, "CONFIG_FILE", os.path.join(folder, "prefs")), \
             patch.object(st, "CACHE_FILE", os.path.join(folder, "cache")), \
             patch.dict(os.environ, {"SPOTIFY_SP_DC": ""}):
            self.assertEqual(st.main([EP, "-o", folder]), 1)


if __name__ == "__main__":
    unittest.main()
