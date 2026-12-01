import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

import spotify_transcript as st


class BrowserError(Exception):
    pass


class TranscriptUnavailable(BrowserError):
    pass


class SpotifyCliTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.out = Path(temp.name)
        self.episode = "A" * 22
        self.fetch = Mock(return_value={"title": "The interview", "show": "My show",
                                        "cues": [{"text": "First line."}, {"text": "Second.", "startMs": 9300}]})
        backend = types.SimpleNamespace(fetch=self.fetch, BrowserError=BrowserError,
                                        TranscriptUnavailable=TranscriptUnavailable)
        for each in [patch.dict(sys.modules, {"spotify_browser": backend}),
                     patch.object(st, "CONFIG_FILE", str(self.out / "prefs.json")),
                     patch.object(st, "CACHE_FILE", str(self.out / "cache.json")),
                     patch.object(st, "fetch_episode_meta", side_effect=AssertionError("unexpected metadata lookup")),
                     patch.object(st, "from_feed", side_effect=AssertionError("unexpected publisher request"))]:
            each.start()
            self.addCleanup(each.stop)

    def run_cli(self, *extras):
        return st.main([self.episode, "-o", str(self.out)] + list(extras))

    def test_normal_cli_fetches_browser_text_without_login_prompt_or_fake_time(self):
        self.assertEqual(self.run_cli("-t"), 0)
        self.fetch.assert_called_once_with(self.episode, force_login=False)
        text = next(self.out.glob("*.md")).read_text()
        self.assertIn("My show", text)
        self.assertIn("First line.", text)
        self.assertNotIn("[0:00]", text)
        self.assertNotIn("Publisher transcript", text)
        self.assertIn("Spotify", text)

    def test_json_retains_supplied_cue_fields(self):
        self.assertEqual(self.run_cli("-f", "json"), 0)
        data = json.loads(next(self.out.glob("*.json")).read_text())
        self.assertEqual(data["section"][1]["startMs"], 9300)
        self.assertNotIn("startMs", data["section"][0])
        self.assertNotIn("endMs", data["section"][1])

    def test_srt_reports_missing_boundaries_and_never_writes_partial_output(self):
        self.assertEqual(self.run_cli("-f", "srt"), 1)
        self.assertFalse(list(self.out.glob("*.srt")))
        self.fetch.return_value["cues"] = [{"text": "Real timing.", "startMs": 300, "endMs": 950}]
        self.assertEqual(self.run_cli("-f", "srt"), 0)
        self.assertIn("00:00:00,300 --> 00:00:00,950", next(self.out.glob("*.srt")).read_text())

    def test_unavailable_and_browser_error_are_distinct(self):
        self.fetch.side_effect = TranscriptUnavailable("This episode has no visible transcript.")
        self.assertEqual(self.run_cli(), 2)
        self.fetch.side_effect = BrowserError("Could not load Spotify.")
        self.assertEqual(self.run_cli(), 1)
        self.assertFalse(list(self.out.glob("*.md")))

    def test_forced_login_is_only_requested_once_per_batch(self):
        self.assertEqual(st.main(["--login", self.episode, "B" * 22, "-o", str(self.out)]), 0)
        self.assertEqual([call.kwargs["force_login"] for call in self.fetch.call_args_list], [True, False])

    def test_launcher_default_uses_browser_and_forgets_legacy_cookie(self):
        (self.out / "prefs.json").write_text(json.dumps({"sp_dc": "obsolete", "format": "md"}))
        with patch("builtins.input", side_effect=[self.episode, "", str(self.out), "md", "n", ""]):
            self.assertEqual(st.main([]), 0)
        self.fetch.assert_called_once_with(self.episode, force_login=False)
        self.assertEqual(json.loads((self.out / "prefs.json").read_text()), {"out_dir": str(self.out), "format": "md"})
