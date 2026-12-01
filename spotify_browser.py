"""Read a Spotify episode through a persistent, app-specific browser profile."""
import re
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit


from spotify_transcript_view import TranscriptUnavailable, read_transcript


class BrowserError(Exception):
    pass


# Read only visible web-player controls. The browser handles all authentication.
_LOGIN = 'button[data-testid="login-button"], a[href*="accounts.spotify.com/login"]'
_ACCOUNT = ('[data-testid="user-widget-link"], [data-testid="user-widget-avatar"], '
            'button[aria-label="Profile"], button[aria-label="Your profile"]')
_VISIBLE_STATE = """([account, login]) => {
    const visible = selector => Array.from(document.querySelectorAll(selector))
        .some(el => el.getClientRects().length && getComputedStyle(el).visibility !== 'hidden');
    if (visible(account)) return 'signed_in';
    if (visible(login)) return 'signed_out';
    return false;
}"""


def _account_state(page, timeout=15000):
    from playwright.sync_api import TimeoutError as WaitTimeout

    location = urlsplit(page.url)
    if location.hostname == "accounts.spotify.com" and "/login" in location.path:
        return "signed_out"
    if location.hostname != "open.spotify.com":
        return "unknown"
    try:
        handle = page.wait_for_function(_VISIBLE_STATE, arg=[_ACCOUNT, _LOGIN], timeout=timeout)
    except WaitTimeout:
        return "unknown"
    try:
        state = handle.json_value()
        if state == "signed_out":
            # The public player header can briefly offer login during hydration.
            try:
                page.locator(_ACCOUNT).filter(visible=True).first.wait_for(timeout=2500)
                return "signed_in"
            except WaitTimeout:
                pass
        return state
    finally:
        handle.dispose()


def _launch(driver, profile, headless):
    from playwright.sync_api import Error

    options = dict(user_data_dir=str(profile), headless=headless, locale="en-US")
    try:
        return driver.chromium.launch_persistent_context(channel="chrome", **options)
    except Error as exc:
        # Retry only an absent browser, never a profile lock or a user-cancelled launch.
        if "not found" not in str(exc).lower() and "executable doesn't exist" not in str(exc).lower():
            raise
    return driver.chromium.launch_persistent_context(channel="chromium", **options)


def _episode_page(context, episode_id):
    page = context.pages[0] if context.pages else context.new_page()
    page.goto("https://open.spotify.com/episode/" + episode_id, wait_until="domcontentloaded")
    return page


def _interactive_login(context, page):
    from playwright.sync_api import Error

    print("Sign in to Spotify in the browser window. The fetcher will continue automatically.",
          file=sys.stderr, flush=True)
    page.bring_to_front()
    if urlsplit(page.url).hostname == "open.spotify.com":
        control = page.locator(_LOGIN).filter(visible=True).first
        control.click(timeout=10000)
    while True:
        pages = context.pages
        if not pages:
            raise BrowserError("The sign-in window was closed. Run the command again to sign in.")
        for candidate in pages:
            if urlsplit(candidate.url).hostname == "open.spotify.com":
                try:
                    if _account_state(candidate, timeout=800) == "signed_in":
                        return
                except Error:
                    # The player may navigate while the sign-in redirect finishes.
                    if candidate.is_closed() or urlsplit(candidate.url).hostname != "open.spotify.com":
                        continue
                    raise
        time.sleep(0.4)


def _fetch(driver, profile, episode_id, force_login=False):
    known_profile = profile.is_dir()
    profile.mkdir(parents=True, exist_ok=True, mode=0o700)
    if known_profile and not force_login:
        context = _launch(driver, profile, headless=True)
        try:
            page = _episode_page(context, episode_id)
            state = _account_state(page)
            if state == "signed_in":
                return read_transcript(page, episode_id)
            if state != "signed_out":
                raise BrowserError("Spotify's web player did not show its account or login controls. Check the connection and retry.")
        finally:
            context.close()

    # Closing the visible context flushes browser-managed state before the headless launch.
    context = _launch(driver, profile, headless=False)
    try:
        page = _episode_page(context, episode_id)
        state = _account_state(page)
        if state == "signed_out":
            _interactive_login(context, page)
        elif state != "signed_in":
            raise BrowserError("Spotify's web player did not show its account or login controls.")
    finally:
        context.close()

    context = _launch(driver, profile, headless=True)
    try:
        page = _episode_page(context, episode_id)
        if _account_state(page) != "signed_in":
            raise BrowserError("The headless web player could not confirm the saved login. Run --login to check the browser session.")
        return read_transcript(page, episode_id)
    finally:
        context.close()


def fetch(episode_id, force_login=False):
    if not re.fullmatch(r"[0-9A-Za-z]{22}", episode_id):
        raise BrowserError("Invalid Spotify episode ID.")
    try:
        from playwright.sync_api import Error, sync_playwright
    except ImportError as exc:
        raise BrowserError("Install the browser dependency with: python3 -m pip install playwright") from exc
    profile = Path.home() / ".config" / "spotify-transcript" / "browser-profile"
    try:
        with sync_playwright() as driver:
            return _fetch(driver, profile, episode_id, force_login)
    except Error as exc:
        message = str(exc).lower()
        if "singleton" in message or "profile appears to be in use" in message:
            raise BrowserError("This fetcher's browser profile is already open. Finish the other run, then retry.") from exc
        if "executable doesn't exist" in message or "not found" in message and "chrom" in message:
            raise BrowserError("Install Chrome or run: python3 -m playwright install chromium") from exc
        raise BrowserError("Spotify's browser window or connection failed. Check that the web player opens, then retry.") from exc
