import unittest

from spotify_transcript_view import TranscriptUnavailable, read_transcript

try:
    from playwright.sync_api import Error, sync_playwright
except ImportError:
    sync_playwright = None


EPISODE = "1fgkX6PDJENzdTQO2eZweM"
URL = "https://open.spotify.com/episode/" + EPISODE
HEADER = """<header data-testid="entity-header"><h1 data-testid="episodeTitle">Field notes</h1>
<a data-testid="showTitle" href="/show/123">Fieldwork</a></header>"""


@unittest.skipUnless(sync_playwright, "requires Playwright and Chromium")
class TranscriptViewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pw = sync_playwright().start()
        cls.addClassCleanup(cls.pw.stop)
        try:
            cls.browser = cls.pw.chromium.launch()
        except Error:
            try:
                cls.browser = cls.pw.chromium.launch(channel="chrome")
            except Error:
                raise unittest.SkipTest("requires Chromium or Chrome")
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.page = self.browser.new_page()
        self.addCleanup(self.page.close)

    def show(self, body, extra="", url=URL):
        html = "<main><article data-testid='episode'>" + HEADER + body + "</article></main>" + extra
        self.page.route("**/*", lambda route: route.fulfill(content_type="text/html; charset=utf-8", body=html))
        self.page.goto(url)

    def test_reads_open_transcript_and_preserves_only_printed_times(self):
        self.show("""<section aria-label="Transcript"><h2>Transcript</h2>
            <ol><li><time>0:03</time> Hello world.</li>
            <li>1:02:05.125 – 1:02:08 Second line.</li><li>No time printed.</li></ol>
            <p hidden>Hidden paragraph.</p></section>""",
            extra='<aside><p>Another episode is playing.</p></aside>')
        self.assertEqual(read_transcript(self.page, EPISODE), {
            "title": "Field notes", "show": "Fieldwork",
            "cues": [{"startMs": 3000, "text": "Hello world."},
                     {"startMs": 3725125, "endMs": 3728000, "text": "Second line."},
                     {"text": "No time printed."}]})

    def test_opens_episode_control_and_reads_named_panel(self):
        self.show("""<button aria-controls="words" onclick="words.hidden=false">Read transcript</button>""",
                  extra="""<div role="dialog" aria-label="Transcript" id="words" hidden>
                  <p>Same words.</p><p>Same words.</p></div>""")
        self.assertEqual(read_transcript(self.page, EPISODE)["cues"],
                         [{"text": "Same words."}, {"text": "Same words."}])

    def test_opens_full_transcript_instead_of_saving_a_preview(self):
        self.show("""<section aria-label="Transcript"><p>First few words…</p>
          <button onclick="this.parentNode.innerHTML='<ol><li>First full line.</li><li>Last full line.</li></ol>'">
          Show full transcript</button></section>""")
        self.assertEqual([cue["text"] for cue in read_transcript(self.page, EPISODE)["cues"]],
                         ["First full line.", "Last full line."])

    def test_unrelated_areas_and_links_are_not_cues(self):
        self.show("""<section><h2>Episode Description</h2><p>Transcript available elsewhere.</p></section>""",
                  extra='<aside aria-label="Transcript"><p>Text for another episode.</p></aside>')
        with self.assertRaises(TranscriptUnavailable):
            read_transcript(self.page, EPISODE)

    def test_refuses_a_different_episode_even_when_it_has_cues(self):
        self.show('<section aria-label="Transcript"><p>Wrong episode.</p></section>',
                  url=URL[:-1] + "N")
        with self.assertRaises(TranscriptUnavailable):
            read_transcript(self.page, EPISODE)

    def test_refuses_partial_virtual_list_and_loading_message(self):
        for body in ['<ol><li aria-setsize="38" aria-posinset="12">Only loaded row.</li></ol>',
                     '<p>Transcript unavailable</p>', '<p>Loading transcript…</p>']:
            with self.subTest(body=body):
                self.show('<section aria-label="Transcript">' + body + '</section>')
                with self.assertRaises(TranscriptUnavailable):
                    read_transcript(self.page, EPISODE)

    def test_plain_transcript_with_a_timestamped_button(self):
        self.show("""<section><h2>Episode transcript</h2>
          <button>02:45<br>Words on another line.</button>
          <button>03:02<br>End of this example.</button></section>""")
        self.assertEqual(read_transcript(self.page, EPISODE)["cues"],
                         [{"startMs": 165000, "text": "Words on another line."},
                          {"startMs": 182000, "text": "End of this example."}])

    def test_episode_information_tab_waits_for_rendered_transcript_rows(self):
        self.show("""<div role="tablist" aria-label="Episode information">
          <button role="tab" aria-controls="transcript-panel"
            onclick="document.querySelector('[role=tabpanel]').hidden=false;setTimeout(()=>{document.getElementById('words').innerHTML='<div><span dir=auto>Opening.</span></div><div><span dir=auto>Closing.</span></div>'},150)">Transcript</button>
          </div><div role="tabpanel" aria-label="Transcript" id="transcript-panel" hidden><div id="words"><p aria-hidden="true"></p></div></div>""")
        self.assertEqual(read_transcript(self.page, EPISODE)["cues"], [{"text": "Opening."}, {"text": "Closing."}])
