import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import spotify_browser as browser


class BrowserSessionTests(unittest.TestCase):
    episode = "a" * 22

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.profile = Path(tmp.name) / "profile"
        self.modes = []
        self.result = {"title": "Episode", "cues": [{"text": "hello"}]}

    def run_session(self, states, force_login=False):
        def context(driver, profile, headless):
            self.assertEqual(profile, self.profile)
            self.modes.append(headless)
            return Mock()

        with patch.object(browser, "_launch", side_effect=context), \
                patch.object(browser, "_episode_page", return_value=Mock()), \
                patch.object(browser, "_account_state", side_effect=states), \
                patch.object(browser, "_interactive_login") as login, \
                patch.object(browser, "read_transcript", return_value=self.result):
            result = browser._fetch(Mock(), self.profile, self.episode, force_login)
        return result, login.call_count

    def test_first_run_signs_in_visibly_then_reads_headless(self):
        result, count = self.run_session(["signed_out", "signed_in"])
        self.assertEqual((result, count, self.modes), (self.result, 1, [False, True]))

    def test_existing_session_never_opens_a_visible_window(self):
        self.profile.mkdir()
        result, count = self.run_session(["signed_in"])
        self.assertEqual((result, count, self.modes), (self.result, 0, [True]))

    def test_expired_session_reopens_login_only_once(self):
        self.profile.mkdir()
        result, count = self.run_session(["signed_out", "signed_out", "signed_in"])
        self.assertEqual((result, count, self.modes), (self.result, 1, [True, False, True]))

    def test_unknown_page_does_not_prompt_for_credentials(self):
        self.profile.mkdir()
        with self.assertRaises(browser.BrowserError):
            self.run_session(["unknown"])
        self.assertEqual(self.modes, [True])

    def test_visible_login_remains_available_until_user_finishes(self):
        try:
            import playwright.sync_api
        except ImportError:
            self.skipTest("requires Playwright")
        login = Mock(url="https://accounts.spotify.com/en/login")
        player = Mock(url="https://open.spotify.com/")
        context = Mock(pages=[player])
        with patch.object(browser.time, "monotonic", side_effect=[0, 601]), \
                patch.object(browser, "_account_state", return_value="signed_in"):
            browser._interactive_login(context, login)
        login.bring_to_front.assert_called_once()

    def test_failed_persistence_does_not_repeat_login(self):
        with self.assertRaises(browser.BrowserError):
            self.run_session(["signed_out", "signed_out"])
        self.assertEqual(self.modes, [False, True])


class PersistentBrowserTests(unittest.TestCase):
    def test_reuse_and_expiry_across_real_browser_processes(self):
        try:
            from playwright.sync_api import Error, sync_playwright
        except ImportError:
            self.skipTest("requires Playwright and Chrome or Chromium")

        episode = "a" * 22
        url = "https://open.spotify.com/episode/" + episode
        generation = 1
        sign_ins = []
        launches = []
        original = browser._launch

        def serve(route):
            request = route.request
            if request.url.startswith("https://accounts.spotify.com/login"):
                sign_ins.append(generation)
                html = '<script>location.replace("https://open.spotify.com/test-return")</script>'
            elif request.url.endswith("/test-return"):
                html = ('<script>document.cookie="fixture=%d; Secure; Max-Age=600; path=/";'
                        'location.replace("%s")</script>') % (generation, url)
            elif request.url == url and ("fixture=%d" % generation) in request.all_headers().get("cookie", ""):
                html = ('<button data-testid="user-widget-link">Profile</button><main>'
                        '<h1>Example</h1><section aria-label="Transcript"><p>Hello.</p></section></main>')
            else:
                html = """<button data-testid="login-button" onclick="location.assign('https://accounts.spotify.com/login')">Log in</button>"""
            route.fulfill(content_type="text/html; charset=utf-8", body=html)

        def launch(driver, profile, headless):
            launches.append(headless)
            # Exercise persistent storage without requiring a graphical desktop in CI.
            try:
                context = original(driver, profile, headless=True)
            except Error as exc:
                if "not found" in str(exc).lower() or "executable doesn't exist" in str(exc).lower():
                    self.skipTest("requires Chrome or Chromium")
                raise
            context.route("**/*", serve)
            return context

        with tempfile.TemporaryDirectory() as tmp, sync_playwright() as driver, patch.object(browser, "_launch", launch):
            profile = Path(tmp) / "profile"
            for generation, expected in [(1, [False, True]), (1, [True]), (2, [True, False, True])]:
                launches.clear()
                result = browser._fetch(driver, profile, episode)
                self.assertEqual(result["cues"], [{"text": "Hello."}])
                self.assertEqual(launches, expected)
        self.assertEqual(sign_ins, [1, 2])
