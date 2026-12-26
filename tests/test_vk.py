"""Offline tests: VK video / live links on "Record a webinar", and unfinished recordings are not thrown away."""
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import VideoDownloader as vd          # noqa: E402
import test_room                      # noqa: E402  (the room worker without a window)

LIVE = "https://vkvideo.ru/live-123_456?list=abc"
PAGE = "https://vk.com/video-123_456"


class VkLink(unittest.TestCase):
    def test_video_and_live_links_become_the_address_the_engine_reads(self):
        for link in (LIVE, "https://vkvideo.ru/video-123_456", "https://vk.ru/video-123_456",
                     "https://m.vk.com/live-123_456", "https://vk.com/wall-5?z=video-123_456%2Fpl"):
            self.assertEqual(vd.vk_link_page(link), PAGE, link)

    def test_the_player_form_keeps_its_key(self):
        self.assertEqual(vd.vk_link_page("https://vk.ru/video_ext.php?oid=-123&id=456&hash=ab12"), PAGE + "?hash=ab12")

    def test_other_links_are_not_vk_videos(self):
        for link in ("https://vk.com/feed", "https://www.youtube.com/watch?v=x", "https://video-1_2.example/x",
                     "https://school.example/room/video-1_2", "https://notvk.com/video-1_2", "", "video-123_456"):
            self.assertEqual(vd.vk_link_page(link), "", link)


class Answers:
    """A stand-in for vk_stream_url: one prepared answer per question."""
    def __init__(self, *answers):
        self.answers, self.cookies = list(answers), []

    def __call__(self, page, cookie, info):
        self.cookies.append(cookie)
        a = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if a == "error":
            raise vd.RoomError("room_err_vk")
        url, live = a
        info.update(title="Meeting", is_live=live, duration=None if live else 100)
        return url


class VkWaiting(unittest.TestCase):
    def wait(self, answers, cookie="", stop=None):
        return vd.vk_wait_for_live(PAGE, stop or threading.Event(), cookie, interval=0.001, resolve=answers)

    def test_a_broadcast_that_has_not_begun_is_waited_for(self):
        url, info = self.wait(Answers(("", False), ("", False), ("u", True)))
        self.assertEqual((url, info["title"], info["late"]), ("u", "Meeting", False))

    def test_on_air_at_the_first_look_means_the_beginning_is_missing(self):
        self.assertTrue(self.wait(Answers(("u", True)))[1]["late"])

    def test_a_finished_video_is_not_late(self):
        url, info = self.wait(Answers(("u", False)))
        self.assertEqual((url, info["late"], info["is_live"]), ("u", False, False))

    def test_a_link_vk_never_answers_for_is_reported(self):
        with self.assertRaises(vd.RoomError) as c:
            self.wait(Answers("error"))
        self.assertEqual(c.exception.key, "room_err_vk_link")

    def test_errors_after_a_good_answer_do_not_end_the_wait(self):
        answers = Answers(("", False), *(["error"] * 30), ("u", True))
        self.assertEqual(self.wait(answers)[0], "u")

    def test_stop_ends_the_wait(self):
        stop = threading.Event()
        stop.set()
        self.assertIsNone(self.wait(Answers(("", False)), stop=stop))

    def test_the_login_file_is_tried_when_vk_refuses_without_it(self):
        answers = Answers("error", ("u", True))
        self.assertEqual(self.wait(answers, cookie="login.txt")[0], "u")
        self.assertEqual(answers.cookies, ["", "login.txt"])


class VkStreamUrlUpcoming(unittest.TestCase):
    def setUp(self):
        import yt_dlp
        self.yt, self.real = yt_dlp, yt_dlp.YoutubeDL
        seen = self.seen = []

        class Fake:
            def __init__(self, opts):
                seen.append(opts)

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def extract_info(self, page, download=False):
                return {"title": "Meeting", "is_live": False, "formats": []}
        yt_dlp.YoutubeDL = Fake

    def tearDown(self):
        self.yt.YoutubeDL = self.real

    def test_no_picture_yet_is_an_answer_not_an_error(self):
        got = {}
        self.assertEqual(vd.vk_stream_url(PAGE, info_out=got, upcoming_ok=True), "")
        self.assertEqual(got["title"], "Meeting")
        self.assertTrue(self.seen[0]["ignore_no_formats_error"])

    def test_without_the_flag_it_is_still_an_error(self):
        with self.assertRaises(vd.RoomError):
            vd.vk_stream_url(PAGE)


class StartRecording(unittest.TestCase):
    def test_a_vk_link_is_accepted_on_the_record_page(self):
        started, said = threading.Event(), []
        app = SimpleNamespace(_room_var=SimpleNamespace(get=lambda: LIVE), _running=False, _ffmpeg="ffmpeg",
                              _dl_dir=tempfile.gettempdir(), _set_busy=lambda *a, **k: None,
                              _prog=SimpleNamespace(set=lambda v: None), _log=lambda *a, **k: None,
                              _set_status=lambda *a, **k: said.append(a[1]), _room_worker=lambda *a: started.set())
        real = vd.shutil.disk_usage
        vd.shutil.disk_usage = lambda p: SimpleNamespace(free=100 * 1024 ** 3)
        try:
            vd.App._start_room(app)
        finally:
            vd.shutil.disk_usage = real
        self.assertTrue(started.wait(5), said)


@unittest.skipUnless(vd._find_ffmpeg(), "ffmpeg is not available")
class VkLinkEndToEnd(unittest.TestCase):
    """The room worker on a VK link: the engine's answer is replaced by a local finished playlist."""
    @classmethod
    def setUpClass(cls):
        import functools
        import http.server
        cls.web = tempfile.mkdtemp()
        subprocess.run([vd._find_ffmpeg(), "-v", "error", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=25", "-f", "lavfi",
                        "-i", "sine=frequency=440", "-t", "8", "-c:v", "libx264", "-g", "50", "-c:a", "aac", "-f", "hls",
                        "-hls_time", "2", "-hls_playlist_type", "vod", os.path.join(cls.web, "v.m3u8")], check=True)

        class Quiet(http.server.SimpleHTTPRequestHandler):
            def log_message(self, *a):
                pass
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=cls.web))
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}/v.m3u8"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        shutil.rmtree(cls.web, ignore_errors=True)

    def test_the_video_is_saved_as_mp4_under_its_title(self):
        folder = tempfile.mkdtemp()
        real = vd.vk_wait_for_live, vd.room_signin
        asked = []

        def wait(page, stop, cookie="", **kw):
            asked.append(page)
            return self.url, {"title": "Meeting day 1", "is_live": False, "duration": 8, "late": False}

        def never(*a, **k):
            raise AssertionError("no webinar room is involved")
        vd.vk_wait_for_live, vd.room_signin = wait, never
        try:
            app = test_room._RoomApp(folder)
            app._room_worker_body(LIVE, app._room_stop)
            self.assertEqual(asked, [PAGE])
            self.assertEqual(sorted(os.listdir(folder)), ["Meeting day 1.mp4"], app.lines)
            self.assertEqual(app.statuses[-1], ("ok", "st_room_done"), app.lines)
        finally:
            vd.vk_wait_for_live, vd.room_signin = real
            shutil.rmtree(folder, ignore_errors=True)


class UnfinishedRecordings(unittest.TestCase):
    TS = (b"\x47" + b"\x00" * 187) * 20

    def setUp(self):
        self.dest = tempfile.mkdtemp()
        self.tmp = os.path.join(self.dest, ".vdl_x")
        os.makedirs(self.tmp)
        self.real = vd.KEEP_PART_BYTES
        vd.KEEP_PART_BYTES = 1000

    def tearDown(self):
        vd.KEEP_PART_BYTES = self.real
        shutil.rmtree(self.dest, ignore_errors=True)

    def deliver(self, name, data, complete=False):
        with open(os.path.join(self.tmp, name), "wb") as f:
            f.write(data)
        vd._deliver(self.tmp, self.dest, complete=complete)
        return sorted(n for n in os.listdir(self.dest) if not n.startswith("."))

    def test_an_interrupted_stream_recording_is_kept(self):
        self.assertEqual(self.deliver("Live.mp4.part", self.TS), ["Live (unfinished).ts"])

    def test_other_unfinished_files_are_still_removed(self):
        self.assertEqual(self.deliver("a.mp4.part", b"x" * 5000), [])

    def test_a_tiny_beginning_is_not_kept(self):
        self.assertEqual(self.deliver("a.mp4.part", self.TS[:376]), [])

    def test_after_a_successful_download_leftovers_are_removed(self):
        self.assertEqual(self.deliver("a.mp4.part", self.TS, complete=True), [])


class MainScreenVkLive(unittest.TestCase):
    def test_a_running_broadcast_is_sent_to_the_record_page(self):
        import yt_dlp
        opts = {"quiet": True, "simulate": True, "match_filter": vd.refuse_live}
        info = {"id": "1", "title": "t", "is_live": True, "url": "http://127.0.0.1:9/x.mp4", "extractor": "vk",
                "extractor_key": "VK", "webpage_url": PAGE}
        with self.assertRaises(Exception) as c:
            with yt_dlp.YoutubeDL(opts) as y:
                y.process_ie_result(info, download=True)
        self.assertEqual(vd.App._diagnose(None, str(c.exception)), ("d_webinar", "warn", "room"))

    def test_a_finished_video_passes(self):
        self.assertIsNone(vd.refuse_live({"is_live": False}))
        self.assertIsNone(vd.refuse_live({}))

    def test_the_button_takes_a_vk_link_to_the_record_page(self):
        got = []
        app = SimpleNamespace(_url_var=SimpleNamespace(get=lambda: LIVE), _room_var=SimpleNamespace(set=got.append),
                              _running=False, _show=lambda n: None, _idle_key=lambda: "ready_room",
                              _set_status=lambda *a, **k: None)
        vd.App._to_room(app)
        self.assertEqual(got, [LIVE])


class NotBegunOnTheMainScreen(unittest.TestCase):
    def check(self, link):
        said = []
        app = SimpleNamespace(_running=False, _url_checking=True, _status_state=("idle", "x", None, {}), _log=lambda *a: None,
                              _render_url_info=lambda: None, _idle_key=lambda: "st_ready",
                              _url_var=SimpleNamespace(get=lambda: link), _diagnose=lambda e: vd.App._diagnose(None, e),
                              _set_status=lambda kind, key, action=None, **k: said.append((kind, key, action)))
        vd.App._url_fail(app, "No video formats found")
        return said

    def test_a_vk_link_gets_the_record_button(self):
        self.assertEqual(self.check(LIVE), [("warn", "d_not_yet", "room")])

    def test_another_site_does_not(self):
        self.assertEqual(self.check("https://video.example/1"), [])


class Texts(unittest.TestCase):
    def test_both_languages_name_vk(self):
        for lang in ("en", "ru"):
            for key in ("room_help", "room_err_link", "room_err_vk_link"):
                self.assertIn("VK", vd.T[lang][key], (lang, key))


if __name__ == "__main__":
    unittest.main()
