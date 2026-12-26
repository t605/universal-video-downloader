"""Offline tests of the Linux-only parts (they run on any system: the platform is faked)."""
import io
import os
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import VideoDownloader as V


class KeepAwake(unittest.TestCase):
    """While a webinar is recorded the laptop must not go to sleep."""

    def fake(self, has_tool=True):
        self.started = []

        def popen(cmd, **kw):
            proc = mock.Mock()
            self.started.append((cmd, kw, proc))
            return proc

        for patch in (mock.patch.object(V.sys, "platform", "linux"),
                      mock.patch.object(V.shutil, "which", lambda n: "/usr/bin/" + n if has_tool else None),
                      mock.patch.object(V.subprocess, "Popen", popen)):
            patch.start()
            self.addCleanup(patch.stop)

    def test_sleep_is_inhibited_and_released(self):
        self.fake()
        V.App._keep_awake(True)
        cmd, kw, proc = self.started[0]
        self.assertIn("systemd-inhibit", cmd[0])
        self.assertIn("--what=sleep:idle", cmd)
        self.assertEqual(cmd[-1], "cat")                    # ends by itself if the program dies
        self.assertEqual(kw["stdin"], V.subprocess.PIPE)
        proc.stdin.close.assert_not_called()
        V.App._keep_awake(False)
        proc.stdin.close.assert_called_once()
        proc.wait.assert_called_once()

    def test_without_systemd_nothing_happens(self):
        self.fake(has_tool=False)
        V.App._keep_awake(True)
        V.App._keep_awake(False)
        self.assertEqual(self.started, [])


class Installer(unittest.TestCase):
    """The Linux installer is made next to the Windows one (.deb, plus a tar.gz for Google Drive)."""

    @classmethod
    def setUpClass(cls):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        sys.path.insert(0, os.path.join(root, "installer"))
        import build_deb
        cls.folder = tempfile.TemporaryDirectory()
        cls.deb, cls.tar = build_deb.build(cls.folder.name)

    @classmethod
    def tearDownClass(cls):
        cls.folder.cleanup()

    def members(self):
        with open(self.deb, "rb") as f:
            data = f.read()
        self.assertEqual(data[:8], b"!<arch>\n")
        out, pos = {}, 8
        while pos < len(data):
            name, size = data[pos:pos + 16].decode().strip(), int(data[pos + 48:pos + 58])
            out[name] = data[pos + 60:pos + 60 + size]
            pos += 60 + size + size % 2
        return out

    def files(self, member):
        with tarfile.open(fileobj=io.BytesIO(self.members()[member]), mode="r:gz") as t:
            return {m.name.lstrip("./"): (m.mode, t.extractfile(m).read()) for m in t.getmembers() if m.isfile()}

    def test_the_package_states_the_program_version_and_needs(self):
        control = self.files("control.tar.gz")["control"][1].decode()
        self.assertIn(f"Version: {V.APP_VER}\n", control)
        for need in ("python3-tk", "python3-venv", "ffmpeg"):
            self.assertIn(need, control)
        self.assertIn("Built with Claude Code", control)

    def test_program_menu_entry_and_icon_are_installed(self):
        got = self.files("data.tar.gz")
        sh = got["opt/universalvideodownloader/VideoDownloader.sh"]
        self.assertEqual(sh[0], 0o755)
        self.assertNotIn(b"\r", sh[1])
        self.assertIn("opt/universalvideodownloader/VideoDownloader.py", got)
        self.assertIn(b"Exec=universalvideodownloader", got["usr/share/applications/universal-video-downloader.desktop"][1])
        self.assertEqual(got["usr/bin/universalvideodownloader"][0], 0o755)
        self.assertEqual(got["usr/share/icons/hicolor/256x256/apps/universalvideodownloader.png"][1][:4], b"\x89PNG")

    def test_the_drive_file_is_named_after_the_version_and_holds_the_installer(self):
        self.assertEqual(os.path.basename(self.tar), f"UniversalVideoDownloader-Linux-{V.APP_VER}.tar.gz")
        with tarfile.open(self.tar, "r:gz") as t:
            names = {m.name: m.mode for m in t.getmembers()}
        top = f"UniversalVideoDownloader-Linux-{V.APP_VER}/"
        self.assertEqual(set(names), {top + n for n in ("UniversalVideoDownloader-Setup.deb", "VideoDownloader.sh",
                                                        "VideoDownloader.py", "README_LINUX.txt", "LICENSE")})
        self.assertEqual(names[top + "VideoDownloader.sh"], 0o755)

    def test_an_installed_program_leaves_no_menu_entry_of_its_own(self):
        """An entry in the home folder would hide the system one and stay behind after uninstalling."""
        sh = self.files("data.tar.gz")["opt/universalvideodownloader/VideoDownloader.sh"][1].decode()
        start = sh.index("# menu entry")
        block = sh[start:sh.index("export LOCALAPPDATA")]
        self.assertIn('case "$HERE" in', block)
        self.assertIn('/opt/*) rm -f "$MENU/universal-video-downloader.desktop"', block)


if __name__ == "__main__":
    unittest.main()
