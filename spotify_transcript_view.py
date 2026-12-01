"""Read transcript cues rendered in the Spotify episode page."""
import re
from urllib.parse import urlsplit


class TranscriptUnavailable(Exception):
    pass


_CLOCK = r"(?:\d+:)?\d{1,3}:\d{2}(?:[.,]\d{1,3})?"
_TIMES = re.compile(r"^(" + _CLOCK + r")(?:\s*[-–—]\s*(" + _CLOCK + r"))?\s+(.+)$", re.S)
_NAME = re.compile(r"^(?:(?:show|read|view|open)(?: full)? |episode )?transcript$", re.I)


def _ms(clock):
    parts = clock.replace(",", ".").split(":")
    seconds = float(parts.pop())
    for power, part in enumerate(reversed(parts), 1):
        seconds += int(part) * 60 ** power
    return round(seconds * 1000)


def _panel(episode):
    named = episode.locator('section[aria-label*="transcript" i], [role=region][aria-label*="transcript" i], '
                            '[data-testid="transcript-container"]').filter(visible=True)
    if named.count():
        return named.first
    heading = episode.get_by_role("heading", name=_NAME)
    if heading.count():
        return heading.first.locator("..")
    return None


def read_transcript(page, episode_id):
    path = urlsplit(page.url)
    if path.hostname != "open.spotify.com" or not re.fullmatch(
            r"/(?:intl-[a-zA-Z-]+/)?episode/" + re.escape(episode_id) + r"/?", path.path):
        raise TranscriptUnavailable("The player did not open the requested episode.")
    main = page.get_by_role("main").first
    title = main.get_by_role("heading", level=1).first
    from playwright.sync_api import TimeoutError as WaitTimeout
    try:
        title.wait_for(state="visible", timeout=10000)
    except WaitTimeout as exc:
        raise TranscriptUnavailable("The requested episode is unavailable in this web player.") from exc
    episode = main.locator('[data-testid="episode"]').first
    if not episode.count():
        episode = main
    result = {"title": title.inner_text().strip()}
    show = episode.locator('a[data-testid="showTitle"], [data-testid="entity-header"] a[href*="/show/"]').first
    if show.count():
        result["show"] = show.inner_text().strip()

    # Spotify loads these tabs after the public episode header has rendered.
    tab = episode.get_by_role("tab", name="Transcript", exact=True)
    try:
        tab.first.wait_for(state="visible", timeout=2500)
    except WaitTimeout:
        pass
    if tab.count() and tab.first.is_visible():
        tab.first.click()
        contents = page.get_by_role("tabpanel", name="Transcript", exact=True)
        sentences = contents.locator('span[dir="auto"]')
        try:
            sentences.first.wait_for(state="attached", timeout=10000)
        except WaitTimeout as exc:
            raise TranscriptUnavailable("Spotify opened the transcript tab but did not display its sentences.") from exc
        # Offscreen rows can have content-visibility:auto. Scroll to skipped text
        # as a reader would, and fail if any rendered sentence cannot be read.
        lines = sentences.evaluate_all("""async rows => {
            const lines = [];
            for (const row of rows) {
                if (!row.checkVisibility({contentVisibilityAuto:true}) || !row.innerText.trim()) {
                    row.scrollIntoView({block:'center', behavior:'instant'});
                    await new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)));
                }
                lines.push(row.checkVisibility({visibilityProperty:true, contentVisibilityAuto:true})
                           ? row.innerText.trim() : '');
            }
            return lines;
        }""")
        if not lines or not all(lines):
            raise TranscriptUnavailable("Spotify displayed only part of the episode transcript.")
        result["cues"] = [{"text": line} for line in lines]
        return result

    panel = _panel(episode)
    if panel is None:
        control = episode.get_by_role("button", name=_NAME).first
        if control.count():
            target = control.get_attribute("aria-controls")
            control.click()
            if target and re.fullmatch(r"[\w-]+", target):
                candidate = page.locator('[id="' + target + '"]')
                if candidate.count():
                    candidate.wait_for(state="visible", timeout=5000)
                    panel = candidate
            if panel is None:
                panel = _panel(episode)
    if panel is None:
        raise TranscriptUnavailable("Spotify's web player shows no transcript for this episode.")
    expand = panel.get_by_role("button", name=re.compile(r"^(show full transcript|show more|read more)$", re.I))
    if expand.count():
        expand.first.click()
    rows = panel.locator('li:visible, [role=listitem]:visible')
    if not rows.count():
        rows = panel.locator('p:visible, button:visible')
    cues = []
    for row in rows.all():
        total = row.get_attribute("aria-setsize")
        if total and (not total.isdigit() or int(total) != rows.count()):
            raise TranscriptUnavailable("Spotify shows only part of the transcript.")
        text = " ".join(row.inner_text().split())
        if not text or re.fullmatch(r"(?:transcript unavailable|loading(?: transcript)?[. …]*|show more|close)", text, re.I):
            continue
        stamp = _TIMES.match(text)
        if stamp:
            cue = {"startMs": _ms(stamp[1]), "text": stamp[3]}
            if stamp[2]:
                cue["endMs"] = _ms(stamp[2])
        else:
            cue = {"text": text}
        cues.append(cue)
    if not cues:
        raise TranscriptUnavailable("Spotify's web player did not display readable transcript cues.")
    result["cues"] = cues
    return result
