#!/usr/bin/env python3
"""
╔══════════════════════════════════════════════════════════════════════╗
║  VIDEO DOWNLOADER  v9.13 — 480p  —  single file, no installer        ║
║  Large-text light interface, English / Russian                       ║
║                                                                      ║
║  Everything is in this one file. Users start VideoDownloader.bat,    ║
║  which installs Python if needed; developers can run:                ║
║      python VideoDownloader.py                                       ║
║                                                                      ║
║  It installs what it needs, finds your cookies, and opens the        ║
║  window. Nothing else to download.                                   ║
║                                                                      ║
║  Command line options (all optional):                                ║
║      --selftest          run diagnostics and a test download         ║
║      --shortcut          put a shortcut on the Desktop               ║
║      --url "<link>"      download one link and exit (no window)      ║
║      --dir "<folder>"    where to save (default: Downloads)          ║
║      --insecure          skip certificate checks (last resort)       ║
║                                                                      ║
║  Also: records webinar rooms and school webinar pages to MP4.        ║
║  Supports 1,700+ sites. Known-tricky ones handled explicitly:        ║
║      VK / vkvideo.ru   session cookie lives on vk.com only, so the   ║
║                        session is copied across all VK domains and   ║
║                        every host variant is tried                   ║
║      YouTube           cookies make yt-dlp pick a broken player      ║
║                        client, so YouTube is tried cookie-free first ║
║      Russian sites     certifi lacks their root CA, so the OS trust  ║
║                        store is used instead                         ║
║      Course platforms  embedded videos are found by scanning the     ║
║                        page, preserving Vimeo privacy hashes         ║
╚══════════════════════════════════════════════════════════════════════╝
"""

import os, sys, re, ssl, glob, time, json, shutil, argparse, subprocess, threading
import webbrowser, urllib.request, urllib.parse, urllib.error, http.client
import base64, socket, struct, http.cookiejar, atexit, functools, unicodedata
from collections import deque
from concurrent.futures import ThreadPoolExecutor

APP_NAME = "Universal Video Downloader"
APP_VER  = "9.39"

def _scrub_url(m) -> str:
    """An address without anything that identifies or logs in the user: no name:password@, no ?query, no #fragment,
    no personal code of a school's e-mail link (/g/<number>/<code>)."""
    try:
        p = urllib.parse.urlsplit(m.group(0))
        netloc = p.netloc.rsplit("@", 1)[-1]
    except ValueError:
        return "(address)"
    path = re.sub(r"(/g/\d+/)[^/]+", r"\1***", p.path)
    return f"{p.scheme}://{netloc}{path}" + ("?…" if p.query or p.fragment else "")


def scrub(text: str) -> str:
    """Text that may be shown to a helper (activity log, "Copy the log", the log file): personal parts are masked."""
    text = re.sub(r"https?://[^\s\"'<>]+", _scrub_url, str(text))
    text = re.sub(r"(/g/\d+/)[A-Za-z0-9_\-]{6,}", r"\1***", text)
    text = re.sub(r"(?i)\b(username)=[^&\n\"']+", r"\1=***", text)          # a typed name may hold spaces
    text = re.sub(r"(?i)\b(e-?mail|phone|token|jwt|sign|hash)=[^&\s\"']+", r"\1=***", text)
    # bounded lengths: an endless word must not freeze the window while it is searched for an e-mail address
    return re.sub(r"[\w.+-]{1,64}(?:@|%40)[\w-]{1,63}\.[\w.-]{1,63}", "***@***", text)


class ScrubbedFile:
    """A text file that masks personal data in everything written to it. It has no `buffer`, so no library can write
    around the mask."""

    encoding = "utf-8"

    def __init__(self, f):
        self._f = f

    def write(self, s):
        self._f.write(scrub(s))
        return len(s)

    def flush(self):
        self._f.flush()

    def isatty(self):
        return False

    def writable(self):
        return True

    def fileno(self):
        return self._f.fileno()


# Under pythonw (no console) sys.stdout/stderr are None, and anything that
# prints would crash. Send that output to a log file instead (fresh each start).
if sys.stdout is None or sys.stderr is None:
    try:
        _log_dir = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"),
                                "VideoDownloader")
        os.makedirs(_log_dir, exist_ok=True)
        _log = open(os.path.join(_log_dir, "VideoDownloader.log"), "w",
                    encoding="utf-8", buffering=1)
    except Exception:
        _log = open(os.devnull, "w")
    _log = ScrubbedFile(_log)
    if sys.stdout is None: sys.stdout = _log
    if sys.stderr is None: sys.stderr = _log

# ══════════════════════════════════════════════════════════════
#  0.  PYTHON GATE  (before tkinter is touched)
# ══════════════════════════════════════════════════════════════
if sys.version_info < (3, 8):
    _m = (f"Python 3.8 or newer is required.\n"
          f"You have {sys.version.split()[0]}.\n\n"
          f"Get it from https://python.org/downloads\n"
          f"On the installer's first screen, tick 'Add Python to PATH'.")
    try:
        import tkinter as _tk
        from tkinter import messagebox as _mb
        _r = _tk.Tk(); _r.withdraw(); _mb.showerror("Python too old", _m)
    except Exception:
        print("ERROR:", _m)
    sys.exit(1)

import tkinter as tk
from tkinter import ttk, filedialog, messagebox


# ══════════════════════════════════════════════════════════════
#  2.  BOOTSTRAP
# ══════════════════════════════════════════════════════════════
# Background tools (pip, winget) must not flash a black console window at the
# user when the app runs under pythonw.
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# The Setup version (built with PyInstaller, see build_installer.ps1) has no Python and no pip:
# yt-dlp, truststore and FFmpeg are inside it. Its engine is refreshed from yt-dlp's own
# single-file release (a zip) kept in ENGINE_ZIP, which goes first on sys.path at the next start.
FROZEN = bool(getattr(sys, "frozen", False))
ENGINE_DIR = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"),
                          "VideoDownloader", "engine")
ENGINE_ZIP = os.path.join(ENGINE_DIR, "yt-dlp.zip")
ENGINE_URL = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp"

def _zip_engine_version() -> str:
    """Version of the yt-dlp kept in ENGINE_ZIP ('' when there is none or it is unreadable)."""
    try:
        import zipfile
        with zipfile.ZipFile(ENGINE_ZIP) as z:
            m = re.search(r"__version__\s*=\s*['\"]([^'\"]+)", z.read("yt_dlp/version.py").decode("utf-8"))
        return m.group(1) if m else ""
    except Exception:
        return ""

ENGINE_SUMS_URL = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/SHA2-256SUMS"
ENGINE_MAX_BYTES = 25 * 1024 * 1024

def _update_engine_zip() -> bool:
    """Setup version only: download yt-dlp's release zip over https into ENGINE_ZIP. Checked before it
    replaces the old one: size at most 25 MB, SHA-256 equal to the release's own SHA2-256SUMS line,
    a real zip with yt_dlp/version.py inside. Any doubt = False and the old engine stays."""
    tmp = f"{ENGINE_ZIP}.{os.getpid()}.{int(time.time())}.tmp"
    try:
        import zipfile, hashlib
        os.makedirs(ENGINE_DIR, exist_ok=True)
        def fetch(url, limit):
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "VideoDownloader"}),
                                        timeout=90) as r:
                data = r.read(limit + 1)
            if len(data) > limit:
                raise ValueError("too large")
            return data
        sums = fetch(ENGINE_SUMS_URL, 1024 * 1024).decode("utf-8", "replace")
        want = ""
        for line in sums.splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[1].lstrip("*") == "yt-dlp":
                want = parts[0].lower()
        if not re.fullmatch(r"[0-9a-f]{64}", want):
            raise ValueError("no checksum for yt-dlp")
        data = fetch(ENGINE_URL, ENGINE_MAX_BYTES)
        if hashlib.sha256(data).hexdigest() != want:
            raise ValueError("checksum mismatch")
        with open(tmp, "wb") as f:
            f.write(data)
        with zipfile.ZipFile(tmp) as z:
            if "yt_dlp/version.py" not in z.namelist():
                raise ValueError("not a yt-dlp release")
        os.replace(tmp, ENGINE_ZIP)
        return True
    except Exception:
        try: os.remove(tmp)
        except OSError: pass
        return False

def _pip(*a) -> bool:
    if FROZEN:
        return False            # no pip in the Setup version
    try:
        return subprocess.run([sys.executable, "-m", "pip", "install", *a, "--quiet"],
                              capture_output=True, timeout=240,
                              creationflags=NO_WINDOW).returncode == 0
    except Exception:
        return False

def _drop_engine_zip():
    """The downloaded engine does not work: forget it (renamed to .bad) and use the bundled one."""
    try: sys.path.remove(ENGINE_ZIP)
    except ValueError: pass
    for k in [k for k in sys.modules if k == "yt_dlp" or k.startswith("yt_dlp.")]:
        del sys.modules[k]
    try: os.replace(ENGINE_ZIP, ENGINE_ZIP + ".bad")
    except OSError: pass

if FROZEN and os.path.isfile(ENGINE_ZIP):
    sys.path.insert(0, ENGINE_ZIP)          # a newer engine downloaded earlier
    try:
        import yt_dlp
        yt_dlp.YoutubeDL                    # a zip that opens but is broken fails here
    except Exception:
        _drop_engine_zip()
try:
    import yt_dlp
except ImportError:
    print("[setup] Installing yt-dlp …"); _pip("yt-dlp[default]"); import yt_dlp

TRUSTSTORE_OK = False
try:
    import truststore; truststore.inject_into_ssl(); TRUSTSTORE_OK = True
except ImportError:
    if _pip("truststore"):
        try:
            import truststore; truststore.inject_into_ssl(); TRUSTSTORE_OK = True
        except Exception:
            pass

# ══════════════════════════════════════════════════════════════
#  3.  CONSTANTS
# ══════════════════════════════════════════════════════════════
# Light, high-contrast colours: the main user is in her late seventies, and dark
# text on a light background is easier to read than the reverse. Blue is the
# one button to press (Fluent 2 style since 9.29); green only means success; red is only used for problems.
C = dict(bg="#F3F6FA", panel="#FFFFFF", panel2="#E9EFF7", nav="#E9EFF7", border="#7D8999",
         header="#FFFFFF", text="#1B1B1B", muted="#4A5260",
         blue="#0F6CBD", green="#107C10", green_text="#0B5E0B", red="#A4262C",
         orange="#7A4A00", soft_blue="#E3EFFB", disabled="#D9DFE7",
         pill_ok="#0B5E0B", pill_ok_bg="#DFF6DD", pill_warn="#7A4A00", pill_warn_bg="#FFF4CE",
         btn_border="#7D8999", btn_dis="#8A8F98")      # Fluent 2 look: the ONE main button is blue; green only means "done"
UI = {"win32": "Segoe UI", "darwin": "Helvetica"}.get(sys.platform, "DejaVu Sans")

FORMAT_MERGE  = ("bestvideo[height<=480][ext=mp4]+bestaudio[ext=m4a]/"
                 "bestvideo[height<=480]+bestaudio/"
                 "best[height<=480][ext=mp4]/best[height<=480]/"
                 # nothing at or below 480p (a Kinescope stream with only 484p, video and sound separate):
                 # take the SMALLEST picture above 480p, then anything at all
                 "worstvideo[height>480]+bestaudio/worst[height>480]/best/bv*+ba/b")
FORMAT_SINGLE = "best[height<=480][ext=mp4]/best[height<=480]/best[ext=mp4]/best"

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")
MONO = {"win32": "Consolas", "darwin": "Menlo"}.get(sys.platform, "DejaVu Sans Mono")

# YouTube: when a cookie file is supplied, yt-dlp defaults to the
# tv_downgraded client, which currently returns UNPLAYABLE /
# "The page needs to be reloaded". These client sets avoid it.
YT_CLIENT_SETS = [
    None,                        # yt-dlp default (best when cookie-free)
    ["default", "web_embedded"], # the documented workaround when using cookies
    ["android_vr"],              # unaffected by SABR / PO-token walls
    ["web_embedded"],
    ["tv_simply"],
    ["ios"],
    ["mweb"],
]

ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
def clean(s) -> str:
    """Strip terminal colour codes and yt-dlp's repeated ERROR: prefixes."""
    s = ANSI.sub("", str(s))
    s = re.sub(r"(?:^|\s)ERROR:\s*", " ", s).strip()
    return re.sub(r"\s+", " ", s)

CHROME_EXT = ("https://chromewebstore.google.com/detail/"
              "get-cookiestxt-locally/cclelndahbckbenkjhflpdbgdldlbecc")
FIREFOX_EXT = "https://addons.mozilla.org/firefox/addon/get-cookies-txt-locally/"

HOME = os.path.expanduser("~")
# Sessions made by the "Log in with a password" window (one file per school)
LOGIN_DIR = os.path.join(os.environ.get("LOCALAPPDATA") or HOME, "VideoDownloader", "logins")
COOKIE_DIRS = [os.path.join(HOME, "Downloads"), os.path.join(HOME, "Desktop"),
               os.path.join(HOME, "OneDrive", "Desktop"),
               os.path.join(HOME, "OneDrive", "Downloads"),
               os.path.dirname(os.path.abspath(__file__)), LOGIN_DIR]

SITES = [("YouTube", "https://www.youtube.com"), ("VK", "https://vk.com"),
         ("Facebook", "https://www.facebook.com"), ("Vimeo", "https://vimeo.com"),
         ("Instagram", "https://www.instagram.com")]

# ══════════════════════════════════════════════════════════════
#  LOGO  (embedded — no separate image file to lose)
#  White panda on transparent, so it sits on the dark header bar.
# ══════════════════════════════════════════════════════════════
LOGO_HEADER_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAEgAAAAxCAYAAAB5wO9OAAAKjUlEQVR4nNWba4xdVRXHf/fOdEpnWsDSlrZMqdCi"
    "gAiUlwkCLWCszyJgxUTiKxGjfDA+kGjkg1ZEMIr4RYMaiakgClVRpFpFYlUoCESxtEUUKOVlKe0g0NK5M38/rLXm"
    "7Dk995xzbyem/JM9556z9157nbXXXnuttc80JPEKQw/QAEaAKuaj7agXgGbym+SZiug1XiECapC9WMrwVGAaMBfY"
    "AUwC9gc2A0/naPQ4jWFgADgZ6AWeADYk44wTyL4uoBDMSPLsncAFwNHAgcAQJqTJwC6gD5gFbAHWAy8D1wG3ef8T"
    "gB8DRyQ0fwRcDDzv92NC2VsBxQs0kmep6vckdWL8i1ahJ2k/E3gX8DFMKH8EfoEJ4AlgJyakXd7nBEy75gGfcR42"
    "AHcAl/rzlvOOX9cBp/vz4BckdVsaJXU9FfVlpZn0nSvpi5K2S1oj6f2S+rqgOSDpG8owImnUf49Ketl/X+Tte6Nv"
    "txoUa3US8HbMBszE1v4Pk5lf6rMyAPwOuBVb96nRTGn2JDP4KeAyTGPeCqxO2vaSGdWiF2iQaW5qt44BPost0T7n"
    "MzS1AfwNONHbdq1BMcPzJK3Tnlgt6RxJPyuou6ZAy5rpjEk6TNJtSZ8hSQu8XZ+608yGjxf3Z0jaXKBNQ5JmJn1K"
    "BdRow0wM9NcCAfw7dz8iaVjSbkktf3a1pMECugdLutKZlLff7b+vV071uyzpZMyRdKfTH/brDkkH1RVQka0J4mc5"
    "wTWSVkq6W9J5kqZJ+oq/XAyaIoT0oKRFkuZLOknSFZKeKWg34tdHJE1R+0nrtMR7zJC0TZkGrU0ESZWAJitTt7Qc"
    "Lul8SWe36bco93J5pILbmatrJcwGgs5pGq/BEyWkC5IxL87VjW1zKXr9+gFgIzAjMXpHAA9ivsdxwD2YccaN3XTg"
    "6hLjGfTDQO/n7Vp+Td2CQLS9sA29btFyXm7ENhaAG/yauSMlkv2qS3VFUrfSn10q6VCZej7mvwckPVSgJWXIa0s7"
    "hBadoonVoqaX+c7z8jz9Ig2KmT/Er5/Atukjgff5s4OxLX0x5qCtBn4PDALvBZ4j04wy5LWlHUKLTu6wXx26DeAx"
    "zNP+nD8f0/7egk6BQeBu4FDgSsx9fwbYji2lBvAP4HjMs50HnIQtwR7Mfe/FhBQeN2SBZt4Dr4MpHbavgzAfq4Cv"
    "kQW3DUBlGjQI/AW4CItTlvvvuzAByRneDNwP/BMTTh9wPfBu4AFMSGFbQiBFtqYOBrvoU4UIjW7DQpW5aWWRgALD"
    "Xn6Jveg64BbgJbKZDE2YltAbxgRwM3AK8AXgT8BurwO4FngD8ILfV7nzIcwQ0ERG2HL6z2AZgaP8eRPKl9gAsM07"
    "LybbZbZh7n8vWQqigUXTo2TRdw82I5d7WeDt9sOWJsC9TnvU21ehP3mpiUSEG/cBb8PCogaUC+hWzAYJszuBX2NC"
    "iq25AfwKcwcgm+2Ib2LwfyU0+rz/zWTCL0PUb/NrUdKrDvJLO3VHBNwEfBO4xHkuDFbzSaPIts0BfoAttccxDbsW"
    "W3J10Mz9bgHvwJZwaFw7RP0twDmMT4XUHbvMN4s284FNmI+3AWjmNSh2HZyJWD4N4PvAm70EljvDz9ZgOp3xENZ0"
    "v9bVoMf92omBT7VtCfAe7/8oJoT1mP15AXgEk8ESCgTUwIQzDfMHVmCGdRRLW7zF72OmR4FTgbVYMuth6qt+vPCz"
    "ydh1sKVmu0DwsxhLnZxd0KYFbMV24Mecl+OisjfH3Ecxx3AtlqWbjKUsP4S9VJNMQD3YrnQktq2fSKZtdY3oLr/W"
    "EVCMXxeh0WcDvyFbEekENjAZzPESmDU2ZuJWfzlx7R+WtFhZMCdlEXYeEVZ822nVCQOizZm5UKIdon5pPhRoUyLq"
    "nyHpP953t4ox6qUlaZc/Wxd0guBRylIU0eh7XrfR79sJSMqEdK5y0XCbEi+4rAbtEM4WWbyXT8GUxZMrcvxVIcZ6"
    "UlK/kljsEMZvgS3gv/77VX4tU+/wfb6FRfexxbdD1L16TJXbI5bEXcCLzmdZ+whlBhhvGuog+JoJzMY7NrGQ4gEf"
    "fDK2Lm/3xuEDVW2RDczTPaYDpnbUZBwsXwzV9iq29KXYxIfzWgdhP3ux87UxAb0EXOONVmHnRr/1+7r+RiTH5yeD"
    "VeG1NdrEy63za92wZBnVvk8Rov3+YJKK5bAKO3f6MJYQi4GGOhiogaVC6qLMkw9mm5gW3+PPytyIWF5gWYY0i9Ap"
    "mvEnXnw75mfM9ufB/Oeppw3ByL1+rSPQGRX1QeMJ56+uOzCVbNvuNGsQvtPTcRPr7iD//ZA3iKj8DuA7/vtlimcw"
    "YrJhLE0bz9ohaLwuYaoIQWMT2dl6lYEOurMSvjpBRA8HBGNB5HlMPQ9IBgsVvwzzNieT7VgtMrszTJZAe4os6VTG"
    "RDMZqwppkq1qN4Xs3L2TeC0/nlKC4RVvBs5j/NcUYCHBEizS3eDtI93RwKLzbVhivWqLjzEXeAmGihDe7zLMNg77"
    "fZXtek1FfTvExN2P2bwxRzHOgU6XdJP29FZTx6xP0kdkZ92bZAd9N0o6Nkeryom7sIaTKI1P7N8gaWHJOMHzqpq0"
    "8wiH8rrgNZ/hJ8dEb64+7yEPSJpdQKOOF/2THFNVCC93u6RLcrTSSZwiO2lJ+9RF8HK505qUrudQ81uxsy0wOxPG"
    "cZQsAd/r5UXM2qdtyhC2pB9bslAvkwiZ7TsQuAr4pN9PyrWbSpZG6dRAR/uxnTgVUCSlVmIvfieWnx0hW/dhvFpk"
    "wmokbaoQ4y3B3PnYMeoibFIL+BJwLNluG3Smkx1IdorIAKz3+9H8jhC54Q9iBns98FNgIVmKNU4poHNPNQR6WjJe"
    "p4idbCp2HncC9lJhuBcz3gGui+BlK1neaY9jH3nDXdg3NKd7hzXA17HAtUW25ebzSVUIgS7soE8RYrnNwY6NJyX8"
    "zOuSZvD2KLaCSs/FYpv/M/Bx4AxMcPcBP/dnoepx2hF2qB1ieRyPfWdY9ySjjN4w5hRegk1q8NMN4r1XJfQrvzAL"
    "dY489alYxnEBdkpxF3b4/2SO8dBEcs9HnIFzyT4e2BuEDduKfZE2gDm1g3TmRUfbIezdtuGbTt1P8Iq+Nl2GadJu"
    "zLHaiNmsv+f6pUc/czFHsz+p2xcQG9QfgLNIduS6MxhfqIZGjWBHMLdgXvT5wKcxW7AWO5ffiAWYqTZdhc1yalQn"
    "AsEfdH+sDbaDj4si9uYz4LAfqVb1YSccb8TchCFs221iH3tekLRNPxfOa1O3KYpuEMvrKWx57SSJxSbqQ/IwwHli"
    "U7D80JmYcOIA8vWUC6HoK9gUDcYLdW+WaqyM24E3kXN4J/pL+zRBVSSwwNGY/zKIad0isgi8Hzisw3FjGafjtRNg"
    "/ui5hZmGi4DvMv7w9P/yrwip0Ip2tzz6sNPbhZgzeDjG9AB2+tmDCXC+1/ezZ7hRhhg/FeAwlih8jty53kQaynZI"
    "DWggn9dJ2+zGPoaoQr+X/TEH9hRMM3f6/SHY8p6JLfUBLARJx92JuQhXYMLZI57cF/+ZJTQub1fCmBYtpzJM9jIV"
    "E9Jsvx/CDPNWLFNaeCK8LwqoLlL7UuRTdSLIth9e/A/E59HYcYe+ywAAAABJRU5ErkJggg=="
)

APP_ICON_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAEAAAABACAYAAACqaXHeAAANdklEQVR42t2beXRc1X3HP79775sZjWSNjG0Ws8grGNsQWgiBkBYS"
    "HLKdEgzYJ9CWEwg1PSknBw6pOS1l82ndEEia0AAJxGEJJQu0QIgDbRYI4GACNosXAsEWsh2MLFu7NNLMu/fXP95oLKGRLIM3cee8"
    "I828efPe73t/y/f3u78rDD9M6W/o/+DEE0+MmguFmuC9hBCEA2gYYxSgFrrWr19fGEmOgWMYIRZYeNADTD167vEa+LwIH1NliqK5"
    "8nXKgQOCoIAK0gk0isgKH/jZpg1rVr1bpl0AkHxx2rTjjguGG0SYL8YIqqgqY2GICCJCCAFVlpugN2zcuPZFwAKDQLCVhK+fMffv"
    "xchDxpjjVYOEEGIYI9KDqmoIIQRAjLFHB+Hi3PiDe9pbt61IZFxfCYDTHfzC10+fs8Q693UNIQohxCJiRMSAmJLGjIWj9MyIhuAB"
    "65z7VK5uYl1b61OPJ7I2hgEALLDwCz9l+uxF1kU3Bx/HICIilrE+EiDQ4GProtPG5Sb0tLe+8GxJE1RKIIT6mXNmCeYlVF3Jcwof"
    "rKGAFxEjXj+S+IQF1sCC5KTyNSMmXfJ0HzThSw5fRUSMF70l+Wi2CsCR04+d44x7teTlDR/sEcQYE4Ke2vjmmpUGwIo9T4wxqho+"
    "4MKjqkFEVFQX7pxt1b9AQeQDqfrv5giCqiicBiCzZ89O9RTMOhGZUdKAiiZgbRIQvPeDvMoeNNAyiTHGoKokoXzPK4GIiKpuNaHn"
    "WNcWwrgIqS1NvgzHqtra2xGguroakeRrRmRPqiYiUCgU6enpIZNJk81mBwG+J8OBKjWQybkyp5fKlDKEQD6f55yzP8e555zN9GlT"
    "cZEbKZF4zw+FQmdXF6tWv8R9P/wR69b/gbq63PsCwYgQRiCxMnnWrAlR0b5mjJmkFUJgMY755s1LWXj+/H1qqz09PVy1+BoefOiR"
    "9wyCtZZ8Po9zDmPMTqxFRIN2Wg1zzUgXd3R0ct01i1l4/nziOMZ7Twhhrx9xHJPNZrnt1m9w6ikfpqura6AAoxrOWdra2pkxYzo1"
    "NdXD+hMzTG5NT0+euXOO5UsXX4T3Hmst1lqMMXv9cM4RxzHGGBZ/9QpC0N0U3tG0rZlz5/8VP7znTgQp+RgZLQBCvjfPx047tez9"
    "RfZthLTWoqr8+Z99iKOOOoK+vr5dPkN/BGlu3s5ll17MnXfcSraqikKxOOy1ZiSvdMghB5c89P7L6bPZLHV1dXgfRgSgP3S2tbVz"
    "3b9czc03/SsAhUJhRPNxuwpNBwh726W2FAoFisWY//zW17nwgoXEcfxu57f7AIyF4ZyluztPVVWGH9x1O/POPIM49mXT3eX1Y1t4"
    "R3t7B5MnH8o9y77LCR86rjzzo9XeMZv5RZGjpaWVuXOO5WcP/6QkvMe53ZtTM1Znflvzdj7x8dN5+KH/4qgjj8B7j3O7X8AyYyyT"
    "w1pLc/N2/vqChTxw/zJyuRwhhFHb/JgFwJgkBO5oaeGqKy/ntlu/gbOWEMJus8Qx5wSNCH2FAsU45qalS1h06RcJIZSJz/syp7EA"
    "QOxj6nI5vnPrLXz6rHn0FQpYk9RtRXaSpvfCVt0BXLoqq7f3gYPGj+fkk04EIJ1KVbzGe7/bWnFAAjAw+QKIUhGvrFnLZ89ZwLxP"
    "nEG+J0+Uipg4cQL19Ucy59hZHD1zJm5A1Wq0GnFAARBCUhWy1tLe0cEjjy3n0UeX0/B6A5Oq6vjTG5u5/ZXvISbJ7vBJJac6V8O0"
    "Y6byyU+dycLz5jNz+rTS74WxA4D3AWsT1f3Bvfdz2+130bB+A1E2RWZaHcX6NHpYmurxEUQmEb7LY5qLaGMPb7y5gVeXvMqy793D"
    "gi+cy1VXXM7BkyYR76KQ4g4kld+0aTNXXv3P/Gb5k1SPryH32SkUT6ymd7JDq8zQVf7SSqDEtdjtk6hdmyf8rpW7vr2MJ/73V3zz"
    "5qV89JSTR0xn3YEi/O9fWMUli/6Bpo1bOegjR5D/TI7u+hTigULAdA+TDisEUfwES88nx2E+nCX3VC3bf9nERRctYtFlF5POpOnu"
    "yVOJK7n9a/MJg3th1WoWXvhF4o5eas6rp/OsWjCCdIfyLBeIh01wInFIEaQQ0Iyh+5w6UlNSRD/Zxu3fuZNsrhrnbMXr3f4UXsSw"
    "ecufuPjSLxN39GLPP5zuM8chPQGClnmqAodlJxIZV3o3WBOae1sphjjREK9Ip1I4IUuoPpSae5sJfTFYqbiQ4fZvrA9cufifaNr4"
    "NjXnTUmE7yrNuuk3c6EYitx9+jUcf9AMggaMmEHl9DOXX8661gayLk1AwYJ0BuKZGfIXTCB9d9OwqzhmV8nH3rJ7Ywz3/+in/Orn"
    "v6b25Ml0n1WbzLxUXnDI2BQZmyLrMuX/MzZFlU1VXtToB2FuNcV5dUg+VJR2RAC6u7v3eFlMVTHG0NnZybdvvYOa8ePIfyaX9J8E"
    "hl1t8aooilePDngFRng+C9LtKZ6Rw09JQ58O+X0zHCGJoohVq18uMao9G+9FhEeXP57E+VMmEtenoFdHnA4pmUOl18jOBjRlKJ6e"
    "Q8KoAQjU1FSz4rnneW7l70tFx+Ie0Yb+tPbhhx8jyqYonlSNeN17LRkGpDfgZ2Xxh6WgMPheZsQauwhfuXIxjY2bSKWisk/QUsvc"
    "7h79KezbW7eyZvVa0lNzxJOjIQ+150MOaNYQjqlCiqMEIIRAJpNhy5a3OfvcL/DAjx9kx46WQTX73T2MMYgIa9e/Ruu2Fsz0akJG"
    "hunh3PNLwn5qBrWD1/XdrmJ1NltFS0srX7niHzn88MM54vDDsNYlFHS3HSCIQHPLDrLZKuJJdphnVUxpbkZj5+/2CP0OsnydgMSK"
    "ToggbQYB7kZDWKIoIp1O09LSSlNT0/teKYpSjnTKUay1Q+Jz0nNgyMd9GElEKoQiOoK3L4aYQijigsFrIBKHM45Y450gBNBqg2YN"
    "pjOgJtEEN9rQ5b0nihypVLQHtFEJfQFSg9mZQcjHfSw5aRHzJp9E3vfhxBJQjskdVQLIDIkO955xLXnfl0Q+MbzTs4O/e+ZrFOMY"
    "I4KKgipqZQgjdLsbw/cIL5CSHfqhTRJWLHes/x/On/pxZmenjurnZtXVD3p//arv09LXQU2UJQzs+wpDe8bN/urYk5Dk8wOfQFHS"
    "NmJTVxOfe+Iqtve24zUQh5Fz+qCBQigC8KWnl/JY47PURtU7hVeS5Ko3IL2DGaHZn32b0lyswPgCdeka/tDWyCVP/1t5XX8kHxBU"
    "SZmIf3/5Pu774+Mckj2IWP1QVtgWQ29AzU4z2G8AqAW7uW9IXAaIg2dCJsfjm5/jypXfwkri3CpWjNXjjOXHG37JjauXMSlTN1Rj"
    "FNTKzvvtdw0IQGQwW/qQ7UWIhqaqxRBzcNV4vvvaI9zy6gM4sUME8+pxYvld0xq+vOIWalM1lRuiBKSo2DfyiSPUA8EELEh3wL3a"
    "jaYqk6E4eCZm6rj2xTt5qOFJnLFl1Q4asGJ5q3Mrf/vUjeUIMMRUFEgLZnMfpqF3aOTJxnGXIB17ofdxlz5AU4J7vhPTGlfUgn7H"
    "OC7KctkzN7Fy2zqc2HLxo7PYw4VPXk9TvpUqmx7s8QfexwjRsx1l9RdAhG7vow7z5ptv9iFsStrqdZ8CQCSYHTHRr9vQYSixquJM"
    "wgX+5skbaOjcSmQcQQOXPr2U1dtfpy5VM9TpkYRZzRrc2h7cy91JYTUQSnxxS2PjK20GQJQVSMIV9rUv0KzBrejEre5Gx5kh3KA/"
    "MmRtmnfyO7jwN9fR2tfJtS/exX83PMXETB3FEFf2M2nBtMakHtmR5ACl/TQYUWBludmzfubsEwz2pZF6hfcmJ8ArOKH3kkPxMzNI"
    "Zxiym6nfxrvjXmbmjmRT1zvD5wg+EZ5CIPP9JmxjL5rpzwE0iLGGov5lQ8OaZwwssI1/XP9yCPp/xliDarzP93FYgaKSubsJt64H"
    "rbUVd/p5DWRdhg0dWyoLrzs5v3T6RPiGQcJ7Y6wJ3j/f0LDmWaC8iiiYcLVq8KWkX/c5CE6gGEjf3UTq8RYwgmb7F0M0EUBLabpJ"
    "Deh6Lp1XIG3KNp+57e1k5rPl7E/7nVxQ/WryfoFYWK+wwLa3/HZrbvzELueiT2vwcWmzkezjRgAQwb2Wx76Rh4xBJ0ZotQVXKs31"
    "BwspaU5k0LRJCsmb+kj/vIXUE61Q1IGpr6pq7FwUeR8v2bRx/X39WwRl8La538ZTps/9D+vcFd7HocRD9/3OMQP0KRKUcFgKf0wV"
    "fmqGMDGCrCmTGekNSGuM3dyHfT2PeasXKerOZbSkBd2DiLXO+Dhe9taGtZeWhA/JTtNB7miBgQf9lBlzFouYpSJiQwihtM1k32pE"
    "/52KmghlgCqT2LNLQqb0BugNyXkLpEwCXkg2T4qIMcYYVQjBL2ncsO56uN7Ajf3GU1EgC/j66XNPFZElIjJPTClG7vM4OUAjSrYu"
    "YYCHMgnJKZ/vTyv6ewOSOuQzqnp944Z1TzLom6PcPD1t2pzTgjHzET5K0KMUxu23bXUy3E6Lgdth6AK2CLIyaHi4ccO6p3Zz8/QQ"
    "3Mu3mDHj5FrI14bgzQHaRqeqmY6NG1e1v0tGQ0WKBf8PKnO0dXVRVl0AAAAASUVORK5CYII="
)
APP_ICON_SMALL_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAACAAAAAgCAYAAABzenr0AAAGWElEQVR42rWXa4xdVRXHf2uvc86de2cudaaPmaZlaAvTUluwIRoT"
    "ytQQagyiBt9BHjFFgZgqpNpP0AhEjZ9sEFErQT6YGDCI0bYy1piKFClNeVSomtIXTFuFeT/u++y9/HDv3HYKaZ3SrnvWzfmwc9Z/"
    "r8f/v7dQNwcEgCXLVn7YvPSaMc9AwIT3ZWICJmoDmO468sa+PafGlKmXhT09CyIyD2F8xjkXcwEshJCKsF18+Nbhw/98C3ACuO7L"
    "L+90afS8arTY+xQwzwUxcaoqPoR+DWH1oUP7jzkguFR/qhotTtO02lioF8aRNPVV59zFXtgCmHRfesVVTmwvYI1yoM4hbmalN4MQ"
    "Amb2f1UDEWfBro6cC9c5UQnBBxBEhPGJCWq1dEYAnHPk8204584IQkQwC+bEEcTWRhZkLnpyQalUYu1117JsaQ8iAvXnjDsHGBwc"
    "pG/HXygWiyRJ8p4gnHOkaYprZNewuVEj9TinTE5O8sB37+WuO9adU4u9+uo/uOnW2ykWi6hqE4RIPWCxWKSjo4NCYbKJ300hKxaL"
    "XLFyBXfdsY4QAmmaknpPmp7Fvcd7T7VaY9WqK7n5pi8xPj6BqmsGFxEGBgbZ+O27+eptX2F0dBzVqEkGIEKapsyf39VEHUURkSpR"
    "dBZXRVVxzhFCYOHCBdNSHkJgfHyc7z24iQ33rJ9KfXNNdBpRNJrEzqkEzjm8r1OIqlIuFzEzfvaTzXzh8zcSQmjGeE8A54VqRIgi"
    "pVAokstlefTnD7OmdzWVSoVMJjMt+MkSnEdT5xgeGWV+VxdPPfkr1vSuJk3TZs1Pt/OWgWCG955SpcyaNVez7Q9P0dqSbfZTpVIl"
    "ivTCAAg+kMT1T1VLVTrzc9j77B5qtZRLlnTT88EeMpmk2WfnFYD3HlXlWP9xHtm8hWf27OSYDbNj88s4E1qLET25hXz50zfy9fXr"
    "yGaz00BE5yP4H7f+iQ2b7qN/RYXsLV1IxyKc1imuUDFe6h9j15Pf5/ndu2nv7CCTZE6O+/vQdlSVvm07uG3jerizmw9cNgs/WaOd"
    "VtTX613SCpNLlOzGK/l93z7afjNGPt9GCP7dAM4mJKfzxYljJ7jnvnvhzm6SRXlqQyXiOObp63/Ixa2dADx+YDvfeeHHzKnMInP9"
    "fExbsN8NIPkEwhQAM1SV4ZERRATvAyGkdVI6fc6B1HuSOOaRh35B/4pKfefDZdC6cuXjHG1xfQKyUVI/1DnBRmvUrsnjXp/EHa1B"
    "0uCBEAK5XI5XXtnHtu19DZqNUK1T7amuqmSSBDHhmRf/SvaaTvxkFVFHJEokireATf0MIqeoODAwFdKP5iEYOHdqCYwoilh/90b+"
    "/sKLLF++rCkk0+XXECf858gJ3onH0dkLoGJUrcZYtUAmSggWkIaIl32VUmmEYYTWKIukRliYgZxCLT0JwKwOIITAlkd/eYZeEHCG"
    "loXsx+eDChVfYVl7N2sXfIRKqDEraWuuXjX7Mr7xoVvIRS38+uAOat5DzmFZByWb3oRmhnNCe3v7WVQHpBiopAZmxC7ieGGAzy2+"
    "lqtmL52mdr1dq+jtWsX9Lz/GeK1AWyZX5wFvgLxbC8zq831GTz0pARlKoRpQ55ioFbmhbwOvjxxGELwF0sbh+kevPcGDLz1GW5Ql"
    "OEPGUqQYIK434cwvHgbEgjtRxb1dw8eQ0xYKtTK37nyAofIYAkSibH1rF5v2bqEz14F5w2JBD5SgEiBy4kRs8NzEH6QSiHaNQyx4"
    "78nHOf49+iY377wfJ459wwe5/dkfkItaIIAlghtJiXdPQOKQYEPaPmte1US+dsqYzygL2l/F8opfmsPKnlbN8q/RoxyaOM7jB7Zz"
    "ojBAVlrwMaCQeWIQPVrBMiIuDZsE4JJLV27VSD/lU18VIZm5KBjVT3aQ9l6EqaBemCgXSDQmkyT4yHAjKcnTQ+i+yaq7KJP4au3P"
    "bx7a/wkFZE7H3OcC9kVVbTczAwuNPZ7ZDUPEcJjuL5o7XDYcZjHWEiWmqZi9U7F4z4Qlvx0yd7QiLp+JLPX/Deo+Ozb09mjzcrpo"
    "0fJLiKOHBW4QkZmflJxAOdQZLqf1OQ+GFEK94RJHUDMJ1pdi3+w/uP/Q1OV0+vV86YrVZu5jAZuHzfBq7hp/PkBan3NiIFJzZgME"
    "/nbkjdeeOzXm/wAuOCukuMg3wgAAAABJRU5ErkJggg=="
)

def _logo_image(b64: str):
    """Decode an embedded PNG into a Tk image. Returns None if Tk can't."""
    try:
        import base64 as _b64
        return tk.PhotoImage(data=_b64.b64decode(b64))
    except Exception:
        return None


# ══════════════════════════════════════════════════════════════
#  4.  HELPERS
# ══════════════════════════════════════════════════════════════
def _darken(h, p=0.15):
    h = h.lstrip("#"); r, g, b = (int(h[i:i+2], 16) for i in (0, 2, 4))
    return "#{:02x}{:02x}{:02x}".format(int(r*(1-p)), int(g*(1-p)), int(b*(1-p)))

def _btn(parent, text, cmd, bg, fg="#FFFFFF", font=(UI, 12), **kw):
    """Flat button that darkens on hover. Its colour lives on the widget
    (b._bg) so _recolor can change it without the hover undoing that."""
    if bg == C["panel2"]:                       # secondary button (Back, Clear, Cancel...): white with a visible edge
        b = tk.Button(parent, text=text, command=cmd, bg="#FFFFFF", fg=fg if fg != "#FFFFFF" else C["text"],
                      font=font, relief=tk.SOLID, bd=1, cursor="hand2", disabledforeground=C["btn_dis"],
                      activebackground=C["soft_blue"], activeforeground=C["text"],
                      highlightthickness=2, highlightbackground="#FFFFFF", highlightcolor=C["blue"], **kw)      # SOLID = a crisp black 1 px edge (Tk draws no coloured ring on a button)
        b._bg = "#FFFFFF"
        def _on(_=None):
            if b["state"] != tk.DISABLED: b.config(bg=C["soft_blue"])
        def _off(_=None): b.config(bg=b._bg)
        b.bind("<Enter>", _on); b.bind("<Leave>", _off)
        b.bind("<FocusIn>", _on); b.bind("<FocusOut>", _off)
        return b
    b = tk.Button(parent, text=text, command=cmd, bg=bg, fg=fg, font=font,
                  relief=tk.FLAT, bd=0, cursor="hand2", disabledforeground="#55606F",
                  activebackground=_darken(bg), activeforeground=fg,
                  highlightthickness=2, highlightbackground=bg, highlightcolor="#1B1B1B", **kw)
    b._bg = bg
    b.bind("<Enter>", lambda _: b["state"] != tk.DISABLED and b.config(bg=_darken(b._bg)))
    b.bind("<Leave>", lambda _: b.config(bg=b._bg))
    return b

def _recolor(b, bg):
    b._bg = bg
    b.config(bg=bg, activebackground=_darken(bg), highlightbackground=bg)

def _cardf(parent, bg=None):
    return tk.Frame(parent, bg=bg or C["panel"], highlightthickness=2,
                    highlightbackground=C["border"], highlightcolor=C["blue"])

def _dur(s):
    if not s: return ""
    m, s = divmod(int(s), 60); h, m = divmod(m, 60)
    return f"{h:02d}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"

def _find_ffmpeg():
    if p := shutil.which("ffmpeg"): return p
    here = os.path.dirname(os.path.abspath(__file__))
    for n in ("ffmpeg.exe", "ffmpeg"):
        p = os.path.join(here, "bin", n)
        if os.path.isfile(p): return p
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None

def valid_cookiefile(p) -> bool:
    try:
        with open(p, "r", encoding="utf-8", errors="ignore") as f: h = f.read(4096)
        return ("Netscape HTTP Cookie File" in h or "HTTP Cookie File" in h
                or h.count("\t") >= 6)
    except Exception:
        return False

def cookie_domains(p) -> list:
    try:
        with open(p, "r", encoding="utf-8", errors="ignore") as f:
            return sorted({ln.split("\t")[0].lstrip(".")
                           for ln in f if ln.strip() and not ln.startswith("#") and "\t" in ln})
    except Exception:
        return []

# ── VK domain handling ────────────────────────────────────────────────────────
# VK runs the same videos under vk.com, vk.ru and vkvideo.ru, but the login
# session cookie (remixsid) is only ever set on vk.com / vk.ru. A cookies.txt
# exported while browsing vkvideo.ru therefore contains device tokens but NO
# session, so private videos fail even though the file "has vkvideo.ru".
# Two fixes, applied together:
#   1. try the same video under every VK host
#   2. copy the VK auth cookies across all three domains into a temp file
VK_HOSTS = ("vkvideo.ru", "vk.ru", "vk.com", "m.vk.com", "vkvideo.com")
VK_AUTH  = ("remixsid", "remixnsid", "remixsuc", "remixsid6", "remixdsid",
            "httoken", "remixstid", "remixstlid", "remixdt", "remixlang")

def is_vk(url) -> bool:
    return any(h in (url or "") for h in VK_HOSTS)

def url_variants(url: str) -> list:
    """Same video expressed under each host the site answers on."""
    if is_vk(url):
        # /live-OID_ID is the page of a live broadcast (or its recording). yt-dlp's
        # VK extractor only knows /video-OID_ID, which is the same video.
        m = re.search(r"/(?:video|live)(-?\d+_\d+)", url or "")
        if m:
            vid = m.group(1)
            return [f"https://vk.com/video{vid}",      # carries remixsid
                    f"https://vk.ru/video{vid}",
                    f"https://vkvideo.ru/video{vid}"]
    return [url]

def vk_listing_variants(url: str) -> list:
    """
    VK channel / playlist / album pages, expressed the way yt-dlp's VK
    extractors expect. vkvideo.ru is a JavaScript app whose HTML contains no
    video links, so scanning it with regexes can never work — the page has to
    go through yt-dlp's VK extractor instead.
    """
    u = url or ""
    out = []

    # Channel:  vkvideo.ru/@name   ->  vk.com/video/@name
    m = re.search(r"(?:vkvideo\.ru|vk\.(?:com|ru))/(?:video/)?@([\w.\-]+)", u)
    if m:
        name = m.group(1)
        out += [f"https://vk.com/video/@{name}",
                f"https://vk.ru/video/@{name}",
                f"https://vkvideo.ru/@{name}"]

    # Playlist / album:  .../playlist/-123_45  or  .../video/playlist/-123_45
    m = re.search(r"/(?:video/)?(?:playlist|album)/(-?\d+_\d+)", u)
    if m:
        pid = m.group(1)
        out += [f"https://vk.com/video/playlist/{pid}",
                f"https://vk.com/videos{pid.split('_')[0]}?section=playlist_{pid.split('_')[1]}",
                f"https://vkvideo.ru/playlist/{pid}"]

    # Community video tab:  .../video-123456  (owner only, no item id)
    m = re.search(r"/videos?(-?\d+)(?:$|[?/])", u)
    if m and not re.search(r"/video-?\d+_\d+", u):
        oid = m.group(1)
        out += [f"https://vk.com/video/@club{oid.lstrip('-')}",
                f"https://vk.com/videos{oid}"]

    seen, uniq = set(), []
    for x in out:
        if x not in seen:
            seen.add(x); uniq.append(x)
    return uniq

SETTINGS_PATH = os.path.join(HOME, ".video_downloader.json")

def load_settings() -> dict:
    """Remembered choices from the last session. Never fails — returns {} if unreadable."""
    try:
        with open(SETTINGS_PATH, "r", encoding="utf-8") as f:
            s = json.load(f)
        return s if isinstance(s, dict) else {}
    except Exception:
        return {}

def save_settings(**kw):
    """Merge kw into the settings file. Best-effort; a failure is never fatal."""
    try:
        s = load_settings()
        s.update({k: v for k, v in kw.items() if v is not None})
        with open(SETTINGS_PATH, "w", encoding="utf-8") as f:
            json.dump(s, f, indent=2)
    except Exception:
        pass

def find_players(html: str) -> list:
    """(player url, kind) for video players yt-dlp can read once it is given
    their address — used when a page itself is "Unsupported URL".
    kinescope: kinescope.io/embed/<id> (generic extractor, page as Referer).
    getcourse: GetCourse's signed player iframe (.../sign-player/?json=...&s=...).
      Schools serve it from regional proxies (e.g. vh-api-1-de.gceuproxy.com)
      that yt-dlp's GetCourseRuPlayer does not match, so the same signed path
      is sent to player02.getcourse.ru, which it does match."""
    import html as _h
    out, seen = [], set()
    for v in re.findall(r'kinescope\.io/(?:embed/)?([A-Za-z0-9]{10,})', html):
        out.append((f"https://kinescope.io/embed/{v}", "kinescope"))
    for v in re.findall(r'(https?://[^"\'\s<>]+/sign-player/?\?[^"\'\s<>]*json=[^"\'\s<>]+)', html):
        v = _h.unescape(v)
        out.append((re.sub(r"^https?://[^/]+", "https://player02.getcourse.ru", v), "getcourse"))
    gs = gc_stream_in_page(html)
    if gs:
        out.append((gs, "gcstream"))
    uniq = []
    for u, k in out:
        if u not in seen:
            seen.add(u); uniq.append((u, k))
    return uniq

class _NoCookieLeak(urllib.request.HTTPRedirectHandler):
    """A Cookie header we set by hand is not sent on to another host when the page redirects there."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and (urllib.parse.urlsplit(newurl).hostname !=
                                urllib.parse.urlsplit(req.full_url).hostname):
            new.headers.pop("Cookie", None); new.unredirected_hdrs.pop("Cookie", None)
        return new

def open_url(req, timeout=25, context=None):
    return urllib.request.build_opener(_NoCookieLeak, urllib.request.HTTPSHandler(context=context)).open(
        req, timeout=timeout)

def gc_lesson_links(html: str, base: str) -> list:
    """[(lesson page address, title)] of a GetCourse course page, in page order, no
    duplicates. A course page only LISTS its lessons; the players are on the lesson pages.
    The title is the lesson's own title: the "available / stop lesson" label, the "watched" marker
    and the description that sit next to it in the list are left out."""
    import html as _h
    def clean_title(inner):
        inner = re.sub(r"<span[^>]*watched[^>]*>.*?</span>", " ", inner, flags=re.S | re.I)
        t = re.sub(r"\s+", " ", _h.unescape(re.sub(r"<[^>]+>", " ", inner))).strip()
        return re.sub(r"\s*(?:просмотрено|viewed)\s*$", "", t, flags=re.I).strip()
    out, seen = [], set()
    # 1. the list rows: <div class="link title" href="/teach/control/lesson/view/id/N"> Title ... </div>
    # 2. any other link to a lesson (page order is kept within each kind)
    for pat in (r"""<div[^>]+class=['"][^'"]*\btitle\b[^'"]*['"][^>]*href=['"](/teach/control/lesson/view/id/\d+)[^'"]*['"][^>]*>(.*?)</div>""",
                r"""<a[^>]+href=['"](/teach/control/lesson/view/id/\d+)[^'"]*['"][^>]*>(.*?)</a>"""):
        for href, inner in re.findall(pat, html, re.S):
            if href in seen:
                continue
            seen.add(href)
            out.append((base + href, clean_title(inner) or href.rsplit("/", 1)[-1]))
    return out

def gc_course_title(html: str) -> str:
    """The course's name (the page title) as a safe folder name; "Course" when there is none."""
    import html as _h
    m = re.search(r"<title>(.*?)</title>", html or "", re.S | re.I)
    name = safe_name(re.sub(r"\s+", " ", _h.unescape(m.group(1))).strip(), 60) if m else ""
    return re.sub(r"\s+", " ", name).strip() or "Course"      # (safe_name leaves gaps where it removed a character)

def gc_substreams(html: str, base: str, own_url: str = "") -> list:
    """Addresses of the sub-courses (folders) a GetCourse course page links to, without itself."""
    own = re.search(r"/stream/view/id/(\d+)", own_url or "")
    out = []
    for sid in re.findall(r"""href=['"]/teach/control/stream/view/id/(\d+)""", html):
        u = f"{base}/teach/control/stream/view/id/{sid}"
        if u not in out and not (own and sid == own.group(1)):
            out.append(u)
    return out

def referer_for(url: str) -> str:
    """The page address without its query string and fragment. Course links carry
    e-mail tracking ids (utm_*, gcmes, gcmlg); those must not travel to the
    player hosts. Kinescope and GetCourse accept the plain page address."""
    if not url:
        return ""
    s = urllib.parse.urlsplit(url)
    return urllib.parse.urlunsplit((s.scheme, s.netloc, s.path, "", ""))

def safe_name(text: str, limit: int = 100) -> str:
    """A title made safe as a Windows file name (no reserved or control
    characters, no trailing dots or spaces, at most `limit` characters)."""
    return re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", text).strip()[:limit].strip(" .")

def kinescope_stream(embed_url: str, referer: str, ctx=None):
    """(stream url, title) read from a Kinescope player page, or None.
    The player page holds the signed HLS address several times: as JSON
    ("\\u0026"), as HTML ("&amp;") and as plain text. yt-dlp's generic extractor
    takes one of them without decoding it, which is a 403. The player is
    domain-locked, so the page must be asked for with the course page as Referer."""
    import html as _h
    try:
        req = urllib.request.Request(embed_url, headers={"User-Agent": UA, "Referer": referer})
        with urllib.request.urlopen(req, timeout=25, context=ctx) as r:
            page = r.read().decode("utf-8", errors="ignore")
    except Exception:
        return None
    # decode the whole page first (JSON escapes, then HTML entities) and match
    # afterwards, so an address written with escaped slashes is found as well
    text = _h.unescape(page.replace("\\u0026", "&").replace("\\u002F", "/").replace("\\/", "/"))
    urls = re.findall(r'https?://[^"\'\s<>]*master\.m3u8[^"\'\s<>]*', text)
    urls.sort(key=lambda u: "sign=" not in u)            # signed address first
    if not urls:
        return None
    m = (re.search(r'og:title"\s+content="([^"]*)"', page)
         or re.search(r"<title>([^<]*)</title>", page))
    return urls[0], (_h.unescape(m.group(1)).strip() if m else "")

def read_link_list(path) -> list:
    """(url, title) pairs from a link list the user made or a script produced.
    .txt: one link per line; any text before the link is its title.
    .json: a list of links, or of {"url", "title"} objects — also accepted
    inside a top-level "links" / "videos" / "items" / "lectures" key."""
    try:
        with open(path, "r", encoding="utf-8-sig", errors="ignore") as f:
            text = f.read()
    except Exception:
        return []
    out = []
    if path.lower().endswith(".json"):
        try:
            data = json.loads(text)
        except ValueError:
            data = None
        if isinstance(data, dict):
            data = next((data[k] for k in ("links", "videos", "items", "lectures")
                         if isinstance(data.get(k), list)), [])
        for it in data if isinstance(data, list) else []:
            if isinstance(it, str):
                out.append((it.strip(), ""))
            elif isinstance(it, dict):
                u = it.get("url") or it.get("link") or it.get("href") or ""
                t = it.get("title") or it.get("name") or ""
                out.append((str(u).strip(), str(t).strip()))
    if not out:                          # .txt, or JSON we could not read
        # Two layouts: "Title: link" on one line, or (Coursera Link Collector)
        # "03  Title  (1080p, 3 min)" with the bare link on the next line.
        above = ""
        for ln in text.splitlines():
            m = re.search(r"https?://[^\s\"'<>]+", ln)
            if not m:
                s = ln.strip()
                if s and not s.startswith("==="):
                    above = s
                continue
            prefix = ln[:m.start()].strip(" \t-|:;,\"'")
            if prefix.lower().startswith(("course page", "subtitles", "transcript")):
                continue                 # not a video
            if not prefix and above:
                prefix = re.sub(r"\s*\([^()]*\)\s*$", "", above)   # drop "(1080p, 3 min)"
            above = ""
            out.append((m.group(0).rstrip(",;"), re.sub(r"\s{2,}", " ", prefix).strip()))
    seen, uniq = set(), []
    for u, t in out:
        if u.startswith("http") and u not in seen:
            seen.add(u); uniq.append((u, t))
    return uniq

def remembered_dir() -> str:
    """Last folder the user picked, if it still exists; otherwise Downloads."""
    d = load_settings().get("download_dir", "")
    if d and os.path.isdir(d):
        return d
    return os.path.join(HOME, "Downloads")

def cookie_header_for(path: str, url: str) -> str:
    """
    Build a Cookie header containing only the cookies that belong to this
    host. Sending the whole jar to every site is what makes VK reject the
    request outright, so scope it.
    """
    # Read the Netscape format by hand as UTF-8: http.cookiejar uses the
    # Windows code page and gives up on the whole file at the first Cyrillic
    # cookie value — and then no cookies were sent at all.
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
    except Exception:
        return ""
    host = host_of(url)
    parts = []
    for ln in lines:
        if ln.startswith("#HttpOnly_"):
            ln = ln[len("#HttpOnly_"):]
        elif not ln.strip() or ln.startswith("#"):
            continue
        p = ln.rstrip("\r\n").split("\t")
        if len(p) < 7:
            continue
        d = p[0].lstrip(".")
        if d and (host == d or host.endswith("." + d) or d.endswith("." + host)):
            parts.append(f"{p[5]}={p[6]}")
    return "; ".join(parts)

def is_bare_domain(url: str) -> bool:
    """A homepage / personalised feed — there is nothing specific to scan."""
    m = re.match(r"https?://[^/]+/?$", (url or "").strip())
    return bool(m)

def native_listing_url(url: str) -> bool:
    """
    True when the page is a video platform's own channel / playlist page.
    These are JavaScript apps: fetch the HTML and you get an empty shell, so
    they must be handed to yt-dlp's extractor rather than scanned.
    """
    u = url or ""
    if is_vk(u):
        return True
    return bool(re.search(
        r"(youtube\.com/(?:@|channel/|c/|playlist|user/))"
        r"|(vimeo\.com/(?:channels/|showcase/|album/|user\d+))"
        r"|(rutube\.ru/(?:channel|plst)/)"
        r"|(ok\.ru/(?:group|profile|video/c))", u))

_TEMP_COOKIES = []

def _cleanup_temp_cookies():
    """The temporary VK cookie copies hold login cookies: they must not stay in the temp folder."""
    for f in _TEMP_COOKIES:
        try: os.remove(f)
        except OSError: pass
atexit.register(_cleanup_temp_cookies)

def _purge_old_temp_cookies(max_age=3600):
    try:
        import tempfile
        for f in glob.glob(os.path.join(tempfile.gettempdir(), "vdl_vk_*.txt")):
            if time.time() - os.path.getmtime(f) > max_age:
                os.remove(f)
    except Exception:
        pass
_purge_old_temp_cookies()

def widen_vk_cookies(path: str) -> str:
    """
    Return a temp cookies.txt where VK auth cookies exist on every VK domain.
    Returns the original path when nothing needed copying.
    """
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            lines = f.readlines()
    except Exception:
        return path

    rows, by_dom = [], {}
    for ln in lines:
        if not ln.strip() or ln.startswith("#"):
            continue
        p = ln.rstrip("\n").split("\t")
        if len(p) < 7:
            continue
        rows.append(p)
        by_dom.setdefault(p[0].lstrip("."), {})[p[5]] = p

    vk_doms = [d for d in by_dom if d in VK_HOSTS]
    if not vk_doms:
        return path

    # Collect the best auth cookie of each name from any VK domain
    best = {}
    for d in vk_doms:
        for name, row in by_dom[d].items():
            if name in VK_AUTH and name not in best:
                best[name] = row

    if "remixsid" not in best:
        return path        # nothing worth copying — the export has no session

    extra = []
    for target in ("vk.com", "vk.ru", "vkvideo.ru"):
        have = by_dom.get(target, {})
        for name, row in best.items():
            if name in have:
                continue
            new = list(row)
            new[0] = "." + target
            new[1] = "TRUE"
            extra.append(new)

    if not extra:
        return path

    try:
        import tempfile
        fd, out = tempfile.mkstemp(prefix="vdl_vk_", suffix=".txt")
        _TEMP_COOKIES.append(out)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("# Netscape HTTP Cookie File\n")
            for p in rows + extra:
                f.write("\t".join(p) + "\n")
        return out
    except Exception:
        return path

def discover_cookies() -> list:
    hits, seen = [], set()
    for d in COOKIE_DIRS:
        if not os.path.isdir(d): continue
        for p in glob.glob(os.path.join(d, "*.txt")):
            rp = os.path.realpath(p)
            if rp in seen or not os.path.isfile(rp): continue
            seen.add(rp)
            if valid_cookiefile(rp):
                hits.append((rp, os.path.getmtime(rp), cookie_domains(rp)))
    return sorted(hits, key=lambda x: x[1], reverse=True)

def host_of(url) -> str:
    """The host (and :port) of a web address, without "www.". Cookies are chosen by it, so it ends where urllib ends
    it (at / ? #), and an address that hides another host (user@, backslash, %xx, look-alike signs) has none: ""."""
    m = re.search(r"https?://([^/?#]+)", url or "")
    host = m.group(1) if m else ""
    for form in (host, unicodedata.normalize("NFKC", host)):
        if not re.fullmatch(r"(\[[0-9A-Fa-f:.]+\]|[^\[\]:@\\/?#%\s]+)(:\d*)?", form):
            return ""
    return re.sub(r"^www\.", "", host.lower())

def is_youtube(url) -> bool:
    return "youtube.com" in (url or "") or "youtu.be" in (url or "")

def firefox_available() -> bool:
    if sys.platform == "win32":
        base = os.path.expandvars(r"%APPDATA%\Mozilla\Firefox\Profiles")
    elif sys.platform == "darwin":
        base = os.path.expanduser("~/Library/Application Support/Firefox/Profiles")
    else:
        base = os.path.expanduser("~/.mozilla/firefox")
    return os.path.isdir(base) and bool(glob.glob(os.path.join(base, "*", "cookies.sqlite")))

# ══════════════════════════════════════════════════════════════
#  4a.  SCHOOL LOGIN  (GetCourse schools: sign in with e-mail + password)
#  The login form of a GetCourse school is a small ajax form: GET the login page
#  (it holds the one-time values csrfToken / requestTime / requestSimpleSign and
#  the form's id), then POST them with the e-mail and password to the same page;
#  the answer is JSON ("redirectUrl" = signed in, "errorMessage" = refused).
#  The session cookies are written to LOGIN_DIR as a normal cookies.txt, so the
#  rest of the program (yt-dlp, page reader) uses them like an exported file.
#  The password is only kept in memory (never logged, never saved to a file).
# ══════════════════════════════════════════════════════════════
class LoginError(Exception):
    """args[0] is a wording key in T (shown to the user); .info is extra text shown with it; .detail is for the log only."""
    def __init__(self, key, info="", detail=""):
        super().__init__(key)
        self.info, self.detail = info, detail

def _write_netscape(jar, path):
    rows = ["# Netscape HTTP Cookie File"]
    soon = int(time.time()) + 30 * 86400      # session cookies get a 30-day life in the file
    for c in jar:
        rows.append("\t".join([
            c.domain, "TRUE" if c.domain.startswith(".") else "FALSE", c.path or "/",
            "TRUE" if c.secure else "FALSE", str(int(c.expires) if c.expires else soon),
            c.name, c.value or ""]))
    tmp = path + ".tmp"                          # written whole, then renamed: never half a file
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(rows) + "\n")
        os.replace(tmp, path)
    except OSError as e:
        try: os.remove(tmp)
        except OSError: pass
        raise LoginError("login_err_disk", clean(e)[:120])

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None

def school_login(page_url, email, password, timeout=30, allow_http=False):
    """Log in to the GetCourse school that page_url belongs to.
    Returns (path of the cookies.txt written, lesson_page_checked).
    The connection is always certificate-checked and always https:// (allow_http is
    for the offline tests only - the password must not travel unencrypted, and the
    "skip certificate check" setting does not apply here, same rule as the room code).
    Raises LoginError(key[, info])."""
    parts = urllib.parse.urlsplit(page_url or "")
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise LoginError("login_err_site")
    if "@" in parts.netloc or "\\" in (page_url or "") or " " in parts.netloc:
        raise LoginError("login_err_address")     # https://school.example@evil.example/ would go to evil.example
    if parts.scheme != "https" and not allow_http:
        raise LoginError("login_err_https")
    origin, host = f"{parts.scheme}://{parts.netloc}", host_of(page_url)
    login_url = origin + "/cms/system/login"
    jar = http.cookiejar.CookieJar()
    tls = urllib.request.HTTPSHandler(context=ssl.create_default_context())
    cookies = urllib.request.HTTPCookieProcessor(jar)
    op = urllib.request.build_opener(cookies, tls)                  # pages: follows redirects
    op_post = urllib.request.build_opener(cookies, tls, _NoRedirect)  # password: never re-sent elsewhere

    def call(url, data=None):
        hdrs = {"User-Agent": UA, "Accept-Language": "ru,en;q=0.8"}
        if data is not None:
            hdrs.update({"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                         "X-Requested-With": "XMLHttpRequest", "Referer": login_url,
                         "Origin": origin, "Accept": "application/json, text/javascript, */*"})
            data = urllib.parse.urlencode(data).encode("utf-8")
        try:
            with (op if data is None else op_post).open(
                    urllib.request.Request(url, data=data, headers=hdrs), timeout=timeout) as r:
                return r.geturl(), r.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as e:
            raise LoginError("login_err_other", f"HTTP {e.code}")
        except Exception as e:
            raise LoginError("login_err_net", clean(e)[:120])

    try:
        _, html = call(login_url)
    except LoginError as e:
        if e.info in ("HTTP 404", "HTTP 403", "HTTP 410"):
            raise LoginError("login_err_site")      # no such login page: not a GetCourse school
        raise
    def val(name):
        m = re.search(r'window\.%s\s*=\s*"?([^";\s]*)' % name, html)
        return m.group(1) if m else ""
    csrf, rtime, rsign = val("csrfToken"), val("requestTime"), val("requestSimpleSign")
    if not (csrf and rtime and rsign) or "xdget" not in html:
        raise LoginError("login_err_site")      # not a GetCourse login page
    # The id of THIS page's login form: the page starts it with
    #   $('[data-xdget-id="r6288_1_1_1_1_1"]').xdget_userForm({ xdgetId: "r6288_1_1_1_1_1", type: "loginUserForm", ...
    # (a text id; sending a guessed number makes the site answer with the login page again).
    xid = (re.search(r'xdget_userForm\(\{\s*xdgetId\s*:\s*["\']?(\w+)["\']?\s*,\s*type\s*:\s*["\']loginUserForm', html)
           or re.search(r'<form[^>]*xdget-loginUserForm[^>]*data-xdget-id="([^"]+)"', html, re.S)
           or re.search(r'"xdgetId"\s*:\s*(\d+)\s*,\s*"type"\s*:\s*"loginUserForm"', html))
    form = {"action": "processXdget", "xdgetId": xid.group(1) if xid else "99945",
            "params[action]": "login", "params[url]": login_url,
            "params[email]": email, "params[password]": password,
            "params[object_type]": val("gcsObjectType") or "cms_page",
            "params[object_id]": val("gcsObjectId") or "-1",
            "requestTime": rtime, "requestSimpleSign": rsign, "_csrf": csrf}
    _, body = call(login_url, form)
    del form                                    # (the password itself stays in memory until the window closes)
    try:
        ans = json.loads(body)
    except ValueError:
        ans = None
    def brief(s):       # what the website answered, for the helper: no tags, no e-mail / password
        s = re.sub(r"<[^>]+>", " ", str(s))
        import html as _h2
        for secret in (email, password):
            if secret and len(secret) >= 3:
                for form in {secret, _h2.escape(secret), urllib.parse.quote(secret), urllib.parse.quote_plus(secret)}:
                    s = s.replace(form, "***")
        return re.sub(r"\s+", " ", s).strip()[:240]
    if not isinstance(ans, dict):
        # A page, not an answer (every GetCourse page mentions "captcha" in its scripts, so the
        # word alone proves nothing): the form was not accepted as a login request.
        raise LoginError("login_err_other", "not JSON: " + brief(body))
    err = re.sub(r"<[^>]+>", " ", str(ans.get("errorMessage") or "")).strip()
    asks_check = lambda s: any(w in s.lower() for w in ("captcha", "капч", "recaptcha"))
    if err:
        raise LoginError("login_err_captcha" if asks_check(err) else "login_err_bad", brief(err))
    if not ans.get("redirectUrl"):
        keys = " ".join(str(k) for k in ans)
        raise LoginError("login_err_captcha" if asks_check(keys) else "login_err_other",
                         "no redirect: " + brief(json.dumps(ans, ensure_ascii=False)))
    # Proof: the lesson page itself must now open instead of sending us to the login page.
    # The password was accepted at this point, so a page that cannot be read (404, timeout)
    # does not throw the login away: the file is saved and the caller is told "not checked".
    checked = False
    if not is_bare_domain(page_url) and "/cms/system/login" not in page_url:
        try:
            final, _ = call(page_url)
            if "/cms/system/login" in final:
                raise LoginError("login_err_verify")
            checked = True
        except LoginError as e:
            if e.args[0] == "login_err_verify":
                raise
    safe = re.sub(r"[^A-Za-z0-9.-]", "_", host)
    path = os.path.join(LOGIN_DIR, f"{safe}.txt")
    _write_netscape(jar, path)
    return path, checked


def gc_form_extras(html: str, page_url: str) -> dict:
    """What the school's page script adds to a form before sending it (read from the page): the request signature - without
    it the school does not process the form -, the page's address, and the consent boxes the form shows (offer / personal
    data; the user agrees to them in the program's dialog). The advertising-mail box is never ticked."""
    def value(name, pattern):
        m = re.search(r"window\." + name + r"\s*=\s*" + pattern, html)
        return m.group(1) if m else ""

    def on(name):
        return value(name, r"(true|!!1|1)\b") != ""
    out = {"fromUrl": page_url}
    when, sign = value("requestTime", r"""['"]?(\d+)"""), value("requestSimpleSign", r"""['"]([0-9A-Za-z]+)['"]""")
    if when and sign:
        out["requestTime"], out["requestSimpleSign"] = when, sign
    if on("globalCheckboxEnabled") and not on("globalCheckboxForPaidOnly"):
        out["globalConfirmCheckbox"] = "on"
    if on("pdpCheckboxEnabled"):
        out["pdpConfirmCheckbox"] = "on"
    return out


def safe_school_address(url: str, host: str, allow_http: bool) -> bool:
    """The same school, and encrypted (plain http only for the offline tests)."""
    u = url.lower()
    return host_of(url) == host and (u.startswith("https://") or (allow_http and u.startswith("http://")))


class _SchoolRedirects(urllib.request.HTTPRedirectHandler):
    """During the entry a redirect is followed only to a safe address of the same school."""
    def __init__(self, host, allow_http):
        self.host, self.allow_http = host, allow_http

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not safe_school_address(newurl, self.host, self.allow_http):
            raise LoginError("login_err_site")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def school_enter_room(page_url, name, email, timeout=30, allow_http=False, phone=""):
    """Enter a GetCourse school's webinar room the way its "Enter the room" button does, for a school
    that has NO password (the page shows a small form: name + e-mail). Added 2026-11-17 after a real
    school's webinar page redirected the program to /enterweb_back (a guest: accountUserId = -1).
    GET the webinar page -> if it shows the form (action .../block-public/process?id=N, same host),
    POST the page's own hidden fields plus name and e-mail -> GET the webinar page again: it must now
    know the visitor (accountUserId > 0) or hold the stream address. The session cookies are written
    like school_login does. Name and e-mail go ONLY to that school, over https with certificate
    checks, and are never logged or saved. Returns the path of the cookies.txt.
    NOT TESTED against a real school (only the fake one in tests\\test_webinar.py). Raises LoginError."""
    parts = urllib.parse.urlsplit(page_url or "")
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise LoginError("login_err_site")
    if "@" in parts.netloc or "\\" in (page_url or "") or " " in parts.netloc:
        raise LoginError("login_err_address")
    if parts.scheme != "https" and not allow_http:
        raise LoginError("login_err_https")
    host = host_of(page_url)
    jar = http.cookiejar.CookieJar()
    tls = urllib.request.HTTPSHandler(context=ssl.create_default_context())
    cookies = urllib.request.HTTPCookieProcessor(jar)
    op = urllib.request.build_opener(cookies, tls, _SchoolRedirects(host, allow_http))
    op_post = urllib.request.build_opener(cookies, tls, _NoRedirect)    # the form data is never re-sent elsewhere

    def call(url, data=None, ref="", ajax=True):
        hdrs = {"User-Agent": UA, "Accept-Language": "ru,en;q=0.8"}
        if data is not None:
            hdrs.update({"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8", "Referer": ref or page_url,
                         "Origin": f"{parts.scheme}://{parts.netloc}",
                         "Accept": "application/json, text/javascript, */*" if ajax else "text/html,*/*;q=0.8"})
            if ajax:                                            # a plain browser form must not look like a script's call
                hdrs["X-Requested-With"] = "XMLHttpRequest"
            data = urllib.parse.urlencode(data).encode("utf-8")
        try:
            with (op if data is None else op_post).open(
                    urllib.request.Request(url, data=data, headers=hdrs), timeout=timeout) as r:
                return r.geturl(), r.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as e:
            if data is not None and 300 <= e.code < 400:      # a redirect after the POST is an answer, not an error
                return url, ""
            raise LoginError("login_err_other", f"HTTP {e.code}")
        except LoginError:
            raise
        except Exception as e:
            raise LoginError("login_err_net", clean(e)[:120])

    def known(html):                                           # does the page know the visitor?
        m = re.search(r"accountUserId\s*=\s*['\"]?(-?\d+)", html)
        return bool((m and int(m.group(1)) > 0) or gc_stream_in_page(html))

    def brief(s):                                              # what the site answered, without tags / your data
        s = re.sub(r"<[^>]+>", " ", str(s))
        for secret in [name, email, phone] + name.split():     # a school may greet by the first name alone
            if secret and len(secret) >= 3:
                s = s.replace(secret, "***")
        return re.sub(r"\s+", " ", s).strip()[:240]

    def saved():
        safe = re.sub(r"[^A-Za-z0-9.-]", "_", host)
        path = os.path.join(LOGIN_DIR, f"{safe}.guest.txt")   # NOT <host>.txt: a saved password login stays
        _write_netscape(jar, path)
        return path

    final, html = call(page_url)
    if not known(html):
        import html as _h
        # "Please introduce yourself": a plain form with the name only (GetCourse webinar pages, found 2026-11-27)
        for fm in re.finditer(r"<form\b([^>]*)>(.*?)</form>", html, re.S):
            if "UserLite[name]" not in fm.group(2):
                continue
            act = re.search(r"""\baction\s*=\s*(["'])(.*?)\1""", fm.group(1))
            action = urllib.parse.urljoin(final, _h.unescape(act.group(2))) if act else final
            if not safe_school_address(action, host, allow_http):
                raise LoginError("login_err_site")             # never post elsewhere or unencrypted
            data = {}
            for im in re.finditer(r"<input\b([^>]*)>", fm.group(2)):
                at = {k.lower(): _h.unescape(v) for k, _, v in re.findall(r'([\w-]+)\s*=\s*(["\'])(.*?)\2', im.group(1), re.S)}
                field = at.get("name", "")
                if not field or field == "UserLite[name]":
                    continue
                if at.get("type", "").lower() == "hidden":
                    data[field] = at.get("value", "")
                elif "email" in field.lower():                 # this form wants an e-mail too
                    if not email:
                        raise LoginError("enter_err_email")
                    data[field] = email
                elif "phone" in field.lower():
                    data[field] = phone
            data["UserLite[name]"] = name
            call(action, data, ref=final, ajax=False)
            final, html = call(page_url)
            inside = known(html) or re.search(r"window\.webinar\w*\s*=", html)
            if "UserLite[name]" in html or not inside:
                raise LoginError("enter_err_fail", "", "the name form: " + ("the page still shows it" if "UserLite[name]" in html
                                 else "the page does not look like the webinar after it"))
            return saved()
        m = re.search(r'<form\b[^>]*\baction="([^"]*block-public/process[^"]*)"[^>]*>(.*?)</form>', html, re.S)
        if not m:
            if is_gc_webinar_link(page_url) and gc_is_broadcast_page(html):
                raise LoginError("enter_not_needed")     # the page shows its broadcast without any entry
            raise LoginError("enter_err_form")
        action = urllib.parse.urljoin(final, _h.unescape(m.group(1)))
        if not safe_school_address(action, host, allow_http):
            raise LoginError("login_err_site")                 # never post elsewhere or unencrypted
        data = {}
        for im in re.finditer(r"<input\b([^>]*)>", m.group(2)):
            at = {k.lower(): _h.unescape(v) for k, _, v in re.findall(r'([\w-]+)\s*=\s*(["\'])(.*?)\2', im.group(1), re.S)}
            nm, typ = at.get("name"), at.get("type", "text").lower()
            if not nm or typ in ("submit", "button", "checkbox", "radio", "file", "password"):
                continue
            data[nm] = at.get("value", "")
            if "full_name" in nm or nm.endswith("[name]"):
                data[nm] = name
            elif "[email]" in nm:
                data[nm] = email
            elif "[phone]" in nm:                              # some schools ask for a phone as well (found 2026-11-25)
                data[nm] = phone
        if not any("[email]" in k for k in data):
            data["formParams[email]"] = email
        if not any("full_name" in k for k in data):
            data["formParams[full_name]"] = name
        data.update(gc_form_extras(html, final))
        if not email:                                          # this form asks for an e-mail: nothing is sent without it
            raise LoginError("enter_err_email")
        _, body = call(action, data, ref=final)
        try:
            ans = json.loads(body) if body.strip() else {}
        except ValueError:
            ans = {}
        err = isinstance(ans, dict) and (ans.get("errorMessage") or ans.get("error") or ans.get("errors"))
        if err:
            raise LoginError("enter_err_fail", brief(err if isinstance(err, str) else json.dumps(err, ensure_ascii=False)))
        # The school's own words. Its page script reads the answer as {success, message, data{defaultMessage, redirectUrl}}.
        inner = ans.get("data") if isinstance(ans, dict) and isinstance(ans.get("data"), dict) else {}
        said = brief((ans.get("message") if isinstance(ans, dict) else "") or inner.get("defaultMessage") or "")
        success = ans.get("success") if isinstance(ans, dict) else None
        if success is False or inner.get("formProcessed") is False:
            raise LoginError("enter_err_fail", said, f"the school did not process the form (success: {success}; "
                             f"data: {','.join(sorted(map(str, inner)))[:80] or '-'}; school said: {said or '-'})")
        # The school's answer may name a page to go to next (redirectUrl): that visit is what makes the entry stick.
        # Followed only on the school's own host, over https.
        def redirects(o, depth=0):
            if depth > 4:
                return []
            if isinstance(o, dict):
                out = [v for k, v in o.items() if isinstance(v, str) and "redirect" in str(k).lower() and v.strip()]
                for v in o.values():
                    out += redirects(v, depth + 1)
                return out
            if isinstance(o, list):
                return [x for v in o for x in redirects(v, depth + 1)]
            return []
        def in_scripts(o, depth=0):           # a next page named by a script of the answer: location.href = '...'
            if depth > 5:
                return []
            if isinstance(o, dict):
                found = re.findall(r"""location(?:\.href)?\s*(?:=|\.(?:replace|assign)\()\s*['"]([^'"]+)['"]""",
                                   str(o.get("javascript") or ""))
                return found + [x for v in o.values() for x in in_scripts(v, depth + 1)]
            if isinstance(o, list):
                return [x for v in o for x in in_scripts(v, depth + 1)]
            return []
        went = ""
        for r in (redirects(ans) + in_scripts(ans))[:3]:
            nxt = urllib.parse.urljoin(final, r)
            if safe_school_address(nxt, host, allow_http):
                try:
                    call(nxt)
                    went = urllib.parse.urlsplit(nxt).path[:60]
                except LoginError:
                    pass
        final, html = call(page_url)
        if not known(html):
            keys = ",".join(sorted(str(k) for k in ans))[:80] if isinstance(ans, dict) else "no JSON"
            detail = (("the page still shows the entry form" if "block-public/process" in html
                       else "the page does not know the visitor")
                      + f" (answer: {keys}; success: {success}; went to: {went or 'nothing'}; school said: {said or '-'})")
            # "success" without being let in: the form was taken as a registration - pressing again cannot help
            raise LoginError("enter_err_registered" if success is True else "enter_err_fail", said, detail)
    return saved()


# ══════════════════════════════════════════════════════════════
#  4b.  WEBINAR ROOMS  (Bizon365 rooms, e.g. online.<school>.ru/room/...)
#  Link -> sign in like the room page does -> read the room's live channel
#  (Socket.IO) until the broadcast is on air -> download every HLS segment
#  directly -> one .ts file -> MP4. ffmpeg's own HLS reader is NOT used: it
#  stalled after ~2 h on a long live playlist (see CLAUDE.md).
# ══════════════════════════════════════════════════════════════
class RoomError(Exception):
    """args[0] is a wording key in T (shown to the user); extra info in .info."""
    def __init__(self, key, **info):
        super().__init__(key); self.key = key; self.info = info


class StreamOver(Exception):
    """Raised by a recorder's `refresh` function when the platform shows that the broadcast is over
    (VK: the video is no longer a live stream). It ends the recording cleanly, it is not an error."""


ROOM_WS ="wss://ws3.bizon365.ru"          # the room page uses this host
ROOM_FIELDS = ("username", "email", "phone", "param1", "param2", "param3", "cu1", "sup")


class HttpStatusError(OSError):
    """The server answered, but not with the file (.status)."""
    def __init__(self, status):
        super().__init__(f"HTTP {status}")
        self.status = status


def connection_problem(e) -> bool:
    """True if trying again later can help: no connection, a broken one, or a server that is busy for the moment.
    False for a clear refusal (403, 404 ...) and for anything unknown."""
    if isinstance(e, HttpStatusError):
        return e.status >= 500 or e.status in (408, 429)
    return isinstance(e, (urllib.error.URLError, TimeoutError, ConnectionError, socket.timeout, ssl.SSLError,
                          http.client.HTTPException))


class IncompletePiece(ConnectionError):
    """The server sent fewer bytes than the piece has."""


def server_answered(e) -> bool:
    """A trouble with the server's answer for this piece (not a dead connection): worth only a short wait."""
    return isinstance(e, (HttpStatusError, IncompletePiece))


def _http(url, data=None, headers=None, timeout=30):
    """(status, bytes). HTTP errors come back as a status, not an exception."""
    if not url.lower().startswith(("http://", "https://")):
        raise OSError("only http and https addresses are used")      # never file:// or ftp://
    url, _, rng = url.partition("#bytes=")                         # a piece that is a byte range of one big file (HLS EXT-X-BYTERANGE)
    h = {"User-Agent": UA}; h.update(headers or {})
    if rng:
        h["Range"] = "bytes=" + rng
    req = urllib.request.Request(url, data=data, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            if rng:
                if r.status != 206:                                  # the whole file would come back for every piece
                    raise OSError("the server ignored the byte range")
                body = r.read()
                a, _, b = rng.partition("-")
                if a.isdigit() and b.isdigit() and len(body) < int(b) - int(a) + 1:
                    raise IncompletePiece("incomplete piece")        # half a piece would silently damage the video
                return 200, body
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        try:
            return e.code, e.read()
        finally:
            e.close()


def room_split_link(link: str):
    """(room address ending in '/', {query values}). RoomError if it is no room link."""
    p = urllib.parse.urlparse((link or "").strip())
    if p.scheme not in ("http", "https") or not re.search(r"/room/[^/]+", p.path):
        raise RoomError("room_err_link")
    scheme, netloc = p.scheme, p.netloc
    if scheme == "http" and (p.hostname or "") not in ("127.0.0.1", "localhost", "::1"):
        scheme, netloc = "https", re.sub(r":80$", "", netloc)     # the link carries the visitor's name and e-mail
    room = urllib.parse.urlunparse((scheme, netloc, p.path.rstrip("/") + "/", "", "", ""))
    return room, dict(urllib.parse.parse_qsl(p.query, keep_blank_values=True))


def room_link_with(link: str, name: str, email: str, phone: str = "") -> str:
    """A Bizon365 room link (/room/...) with the viewer's name, e-mail (and phone, if typed) added as the room's own link
    carries them (username=, email=, phone=): the room then lets the program in like a viewer who filled in the entry form. Nothing is sent anywhere."""
    room_split_link(link)
    p = urllib.parse.urlsplit(link.strip())
    q = dict(urllib.parse.parse_qsl(p.query, keep_blank_values=True))
    q["username"], q["email"] = name, email
    if phone:
        q["phone"] = phone
    return urllib.parse.urlunsplit((p.scheme, p.netloc, p.path, urllib.parse.urlencode(q), ""))


GC_STREAM_RE = re.compile(r"https?://[A-Za-z0-9.-]*getcourse\.ru/playlist/[0-9a-f]{32}/master\.m3u8[^\"'\s<>\\]*")


def is_gc_webinar_link(link: str) -> bool:
    """A webinar page of a GetCourse school: /pl/webinar/show?id=... (the school's own broadcast,
    not a Bizon365 "/room/" link)."""
    p = urllib.parse.urlparse((link or "").strip())
    return p.scheme in ("http", "https") and bool(re.search(r"/pl/webinar/(?:show|view)", p.path))


def gc_stream_in_page(html: str) -> str:
    """The playlist address a GetCourse webinar page holds in its player settings ('' if none).
    Templates such as .../playlist/{hash}/... are skipped (the real address has 32 hex characters)."""
    import html as _h
    dec = _h.unescape(html).replace("\\/", "/").replace("\\u0026", "&")
    m = GC_STREAM_RE.search(dec)
    return m.group(0) if m else ""


def gc_read_page(link: str, cookie_header: str = "", ctx=None) -> str:
    """The text of a GetCourse webinar page (needs the school's login). RoomError('room_err_gc_page') if unreadable."""
    hdrs = {"User-Agent": UA, "Accept-Language": "ru,en;q=0.8"}
    if cookie_header:
        hdrs["Cookie"] = cookie_header
    try:
        with open_url(urllib.request.Request(link, headers=hdrs), 30, ctx) as r:
            return r.read().decode("utf-8", errors="ignore")
    except Exception:
        raise RoomError("room_err_gc_page")


def gc_webinar_stream(link: str, cookie_header: str = "", ctx=None, page: str = ""):
    """(playlist address, name) read from a GetCourse webinar page. The page needs the school's login.
    RoomError('room_err_gc_page') if the page cannot be read, ('room_err_gc_nostream') if it holds no stream."""
    page = page or gc_read_page(link, cookie_header, ctx)
    url = gc_stream_in_page(page)
    if not url:
        raise RoomError("room_err_gc_nostream")
    wid = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(link).query)).get("id", "")
    return url, ("webinar " + wid).strip()


def gc_fetch(url: str, origin: str) -> bytes:
    """One request for the school's stream server (it wants the school as Referer). OSError unless HTTP 200."""
    st, body = _http(url, headers={"Referer": origin + "/", "Origin": origin}, timeout=30)
    if st != 200:
        raise HttpStatusError(st)
    return body


def gc_wait_for_playlist(url: str, origin: str, stop, poll: float = 10.0, fetch=None) -> bool:
    """Wait until the playlist answers with a real playlist (the broadcast is on air).
    True when it does, False if `stop` was set first. The server answers an error while nothing is on air."""
    get = fetch or (lambda u: gc_fetch(u, origin))
    while not stop.is_set():
        try:
            if b"#EXTM3U" in get(url)[:400]:
                return True
        except Exception:
            pass
        stop.wait(poll)
    return False


# ── school LIVE webinar through the school's video service (found 2026-11-20 on a real school page, webinar.subtype = 1) ──
# The page's own static playlist address answers 404 (`webinarStreamViaVhBridge = true`). The real address comes from the video
# service: the page holds a viewer token  loadWebinarVideoByStreamJwt('<jwt>')  (payload {"id": <webinar id>}); POST it as the
# form field "jwt" to https://<api host>/api/live-master-api/v1/get-stream-info  (headers Origin/Referer = the school) ->
# {"status":"ok","isset_closed_tasks":false,"tasks":[{"task_id","process_id","playlists":[master address, master address]}]}.
# `tasks` is empty while nothing is on air. The master addresses carry a signature and work with gc_fetch + RoomRecorder.
GC_LIVE_API_HOSTS = ["live-master-api-union.gcfiles.net", "live-pp1.gcfiles.net"]


def gc_viewer_jwt(page: str) -> str:
    """The viewer token a school's live webinar page holds for its video service ('' if none)."""
    m = re.search(r"loadWebinarVideoByStreamJwt\(\s*['\"](eyJ[0-9A-Za-z_\-.]+)['\"]", page)
    return m.group(1) if m else ""


def _post_form(url: str, fields: dict, origin: str, timeout: float = 30):
    """(status, bytes) of a multipart/form-data POST like the browser's FormData (the video service wants the school as Origin)."""
    b = "----WebKitFormBoundary" + os.urandom(8).hex()
    data = b"".join(f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode() for k, v in fields.items())
    data += f"--{b}--\r\n".encode()
    return _http(url, data=data, headers={"Content-Type": f"multipart/form-data; boundary={b}", "Origin": origin,
                                          "Referer": origin + "/"}, timeout=timeout)


def gc_live_info(jwt: str, origin: str, post=None) -> dict:
    """The video service's answer about the school's running stream. RoomError('room_err_gc_info') if no server answers."""
    post = post or (lambda url, fields: _post_form(url, fields, origin))
    for host in GC_LIVE_API_HOSTS:
        try:
            st, body = post(f"https://{host}/api/live-master-api/v1/get-stream-info", {"jwt": jwt})
            info = json.loads(body.decode("utf-8", "replace"))
        except (OSError, ValueError):
            continue
        if st == 200 and isinstance(info, dict) and info.get("status") == "ok":
            return info
    raise RoomError("room_err_gc_info")


def gc_live_playlists(info: dict):
    """([master playlist addresses], ended) from get-stream-info: no addresses while nothing is on air;
    ended = the service knows closed streams and has no running one."""
    tasks = info.get("tasks") or []
    if not tasks or not isinstance(tasks[0], dict):
        return [], bool(info.get("isset_closed_tasks"))
    pls = [p for p in (tasks[0].get("playlists") or []) if isinstance(p, str) and p.lower().startswith(("http://", "https://"))]
    return pls, False


def _first_live_playlist(pls, get):
    for u in pls:
        try:
            if b"#EXTM3U" in get(u)[:400]:
                return u
        except Exception:
            continue
    return ""


def _newest_piece(master: str, get):
    """(number of the newest piece, the list has ended) of a stream; (None, False) if it answers but lists no pieces.
    Raises if it does not answer with a playlist."""
    text = get(master).decode("utf-8", "replace")
    if "#EXTM3U" not in text[:400]:
        raise ValueError("no playlist")
    media = hls_best_variant(text, master)
    if media:
        text = get(media).decode("utf-8", "replace")
    pl = hls_parse(text, media or master)
    return (pl["segments"][-1][0] if pl["segments"] else None), pl["endlist"]


def _moving_playlist(pls, get, stop=None, look: float = 5.5, looks: int = 4):
    """(address of a stream whose pieces ADVANCE, '' if none does; address of the first stream that answers, '' if none).
    A school may give two streams of which one answers but stands still (found 2026-12-21). The lists move in steps of
    about 6 seconds, so they are looked at a few times before one is called still."""
    seen, answering = {}, ""
    for n in range(looks):
        for u in pls:
            try:
                newest, ended = _newest_piece(u, get)
            except Exception:
                continue
            answering = answering or u
            if newest is None:
                continue
            if ended or (u in seen and newest != seen[u]):
                return u, answering
            seen.setdefault(u, newest)
        if not seen:                              # nothing lists a piece: there is nothing to watch
            return answering, answering
        if n + 1 < looks:
            if stop is None:
                time.sleep(look)
            elif stop.wait(look):
                break
    return "", answering


def gc_wait_for_live(jwt: str, origin: str, stop, poll: float = 10.0, post=None, get=None, look: float = 5.5):
    """Wait until the school's live stream is on air. (master playlist address, on_air_at_first_look) or None if `stop` was set first.
    A stream that moves is preferred; if the streams answer but none moves for three rounds, the first one is taken.
    RoomError('room_err_gc_info') if the video service cannot be asked at all."""
    get = get or (lambda u: gc_fetch(u, origin))
    first, fails, still = True, 0, 0
    while not stop.is_set():
        try:
            pls, _ended = gc_live_playlists(gc_live_info(jwt, origin, post))
        except RoomError:                       # the wait can last hours: one failed answer must not end it
            fails += 1
            if fails >= 5:
                raise
            stop.wait(poll)
            continue
        fails = 0
        url, answering = _moving_playlist(pls, get, stop, look)
        if stop.is_set():
            break
        if answering and not url:
            still += 1
            if still >= 3:
                url = answering
        if url:
            return url, first
        if not pls:                             # only "nothing on air" means we were early; a playlist that did not answer yet does not
            first = False
        stop.wait(poll)
    return None


def gc_live_refresh(jwt: str, origin: str, post=None, get=None, prefer: str = "", moving: bool = False, look: float = 5.5):
    """A fresh master playlist address of the running stream (RoomRecorder's refresh). None if there is no usable one now;
    StreamOver when the service shows the broadcast as finished (the recorder asks twice before it believes it).
    prefer: the address in use - its server is asked first (a quick renewal). moving=True: the recording is stuck, so
    only a stream whose pieces advance will do."""
    get = get or (lambda u: gc_fetch(u, origin))
    pls, ended = gc_live_playlists(gc_live_info(jwt, origin, post))
    if not pls:
        if ended:
            raise StreamOver()
        return None
    if moving:
        return _moving_playlist(pls, get, look=look, looks=3)[0] or None
    host = urllib.parse.urlparse(prefer).netloc
    return _first_live_playlist(sorted(pls, key=lambda u: urllib.parse.urlparse(u).netloc != host), get) or None


def gc_kinescope_source(page: str) -> str:
    """The Kinescope player a school's webinar page uses for its broadcast ('' if it uses something else). Such a page also
    holds a token for the school's video service, but that service knows nothing about the broadcast and answers "nothing
    on air" for ever (found 2026-12-01)."""
    if re.search(r"webinarStreamViaVhBridge\s*=\s*true", page):
        return ""
    m = re.search(r"""\bsource\s*:\s*['"](https://kinescope\.io/embed/[A-Za-z0-9_-]+)['"]""", page)
    return m.group(1) if m else ""


def gc_is_broadcast_page(page: str) -> bool:
    """True when a school's webinar page shows a broadcast that only "Record a webinar" can save: a Kinescope broadcast, a
    stream of the school's video service, or a recording played on a schedule. The ordinary download must not take it."""
    return bool(gc_kinescope_source(page) or gc_viewer_jwt(page) or re.search(r"webinar\.subtype\s*=\s*2\b", page))


def gc_wait_for_kinescope(embed: str, referer: str, stop, interval: float = 10.0, fetch=None, resolve=None):
    """Wait until a Kinescope broadcast is on air. Returns (picture playlist, separate sound playlist or '', on air at the
    first look, whole length in seconds if it is a finished recording else 0), or None if `stop` was set first.
    RoomError('room_err_gc_nostream') if the player never gives a stream address (30 tries, five minutes; once it has given
    one, the wait goes on through any trouble), ('room_err_enc') if protected."""
    get = fetch or (lambda u: gc_fetch(u, "https://kinescope.io"))
    resolve = resolve or (lambda: kinescope_stream(embed, referer))
    master, first, no_player, looks = "", True, 0, 0
    while not stop.is_set():
        looks += 1
        if not master or looks % 30 == 0:         # a later broadcast may come under a new address
            got = resolve()
            if got:
                master = got[0]
            elif not master:
                no_player += 1
                if no_player >= 30:
                    raise RoomError("room_err_gc_nostream")
                stop.wait(interval)
                continue
        try:
            text = get(master).decode("utf-8", "replace")
            picture = hls_best_variant(text, master) or (master if "#EXTINF" in text else "")
            if picture:
                media = text if picture == master else get(picture).decode("utf-8", "replace")
                info = hls_parse(media, picture)
                if info["encrypted"]:
                    raise RoomError("room_err_enc")
                if info["segments"]:
                    side = hls_variant_audio(text, master, picture) if picture != master else ""
                    whole = sum(s[2] for s in info["segments"]) if info["endlist"] else 0
                    return picture, side, first, whole
            first = False                         # we looked and nothing was on air: we are in time
        except RoomError:
            raise
        except Exception as e:                    # nothing on air yet, or no connection for a moment: the wait goes on
            if server_answered(e):                # the server answered "not here": we looked, we are in time
                first = False
        stop.wait(interval)
    return None


# ── school "auto-webinar" (a recording that the school plays on a schedule, GetCourse webinar.subtype = 2) ──
# Found 2026-11-17 on a real school: the page opens a Socket.IO channel (hosts/path/ids are in the page),
# joins `public_auto_<id>_<launch>` and asks `initAutoWebinar`; the answer is an 'update' event with
# actionType 4 (video): its `url` holds /player/<hash>/, plus videoTimestamp and videoOffset. The school's own
# /pl/fileservice/api/aw-master?hash=..&start=..&timeoffset=.. returns the path of a master playlist on a
# "vh" host; its variants point to .../get-media-playlist?jwt=..; the same address with get-video-info
# returns JSON {data:{urls:[{url,dur}...], host}}: the WHOLE video from segment 0 (not a sliding window).
GC_MASTER_HOSTS = ["https://player-ua.gceuproxy.com", "https://vh-api-1-de.gceuproxy.com",
                   "https://vh-api2-hel1-dc8.gceuproxy.com", "https://vhapi04.getcourse.ru",
                   "https://vhapi02.getcourse.ru", "https://vhapi03.getcourse.ru"]
GC_CDN_ORDERS = ["cdnvideo,integros,gcore", "gcore,kievstar,cdnvideo,integros", "kievstar,cdnvideo,gcore,integros"]
GC_AUTO_URL = "https://autoweb.invalid/playlist.m3u8"       # name of the playlist we build ourselves


def gc_auto_info(page: str) -> dict:
    """The values a school auto-webinar page holds for its live channel; {} when the page is not an
    auto-webinar. Keys: wid, sign, visitor, launch, account, session, user, hosts, path."""
    def one(pat):
        m = re.search(pat, page)
        return m.group(1) if m else ""
    if one(r"webinar\.subtype\s*=\s*(\d+)") != "2":
        return {}
    try:
        hosts = json.loads(one(r"webinarWebsocketHosts\s*=\s*(\[[^\]]*\])") or "[]")
    except ValueError:
        hosts = []
    info = {"wid": one(r"webinar\.id\s*=\s*(\d+)"), "sign": one(r"webinar\.sign\s*=\s*'([^']+)'"),
            "visitor": one(r"webinar\.visitorId\s*=\s*'([^']*)'"), "launch": one(r"webinar\.launchId\s*=\s*(\d+)"),
            "account": one(r"window\.accountId\s*=\s*(\d+)"), "session": one(r"window\.gcSessionId\s*=\s*(\d+)"),
            "user": one(r"window\.accountUserId\s*=\s*(-?\d+)"),
            "hosts": [h for h in hosts if isinstance(h, str) and re.fullmatch(r"[A-Za-z0-9.-]+", h)],
            "path": one(r'webinarWebsocketPath\s*=\s*"([^"]+)"').replace("\\/", "/")}
    if not (info["wid"] and info["sign"] and info["launch"] and info["account"] and info["hosts"] and info["path"]):
        raise RoomError("room_err_gc_nostream")
    # -1 = no account. With the name form gone, the school has let this visitor in by name alone.
    by_name = info["user"] == "-1" and "UserLite[name]" not in page
    if not info["user"] or (info["user"].startswith("-") and not by_name):   # not logged in: the channel would refuse us
        raise RoomError("room_err_gc_page")
    return info


def gc_wait_for_video(info: dict, origin: str, stop, ws_url=None, reconnects=6, resend=30.0):
    """Wait on the webinar channel for the school's video message.
    Returns {'hash','start','offset'} for a video on the school's own servers, {'embed'} for one shown by a Kinescope
    player (found 2026-12-17: the program waited for ever, the address has no /player/ in it), or None if `stop` was set
    first. RoomError('room_err_gc_socket') if the channel cannot be opened. `ws_url(host)` gives the base address
    (tests use ws://127.0.0.1:port)."""
    ws_url = ws_url or (lambda h: "wss://" + h)
    chans = ["public_%s" % info["wid"], "public_%s_%s" % (info["wid"], info["launch"]),
             "public_auto_%s_%s" % (info["wid"], info["launch"])]
    qs = urllib.parse.urlencode({
        "accountId": info["account"], "sessionId": info["session"], "webinarId": info["wid"],
        "userId": info["user"], "sign": info["sign"], "launchId": info["launch"],
        "visitorId": info["visitor"], "EIO": "3", "transport": "websocket"})
    tries = 0
    while not stop.is_set():
        host = info["hosts"][tries % len(info["hosts"])]
        ws = None
        try:
            ws = WS(f"{ws_url(host)}{info['path'].rstrip('/')}/?{qs}", origin)
            first = ws.recv(15) or ""
            if not first.startswith("0"):
                raise RoomError("room_err_gc_socket")
            ping = json.loads(first[1:]).get("pingInterval", 25000) / 1000.0
            # Newer school servers connect the namespace themselves ("40") and CLOSE the channel if the client sends one too
            # (found 2026-11-26: the webinar that should start in 20 minutes gave "could not connect"). Older ones wait for it.
            if not (ws.recv(2.0) or "").startswith("40"):
                ws.send("40")
            for c in chans:
                ws.send("42" + json.dumps(["join", {"channel": c, "sign": info["sign"]}]))
            ask = lambda: ws.send("42" + json.dumps(["initAutoWebinar", {"id": int(info["wid"]), "launchNumber": str(info["launch"])}]))
            ask()
            now = time.time(); next_ping, next_ask = now + ping, now + resend
            while not stop.is_set():
                now = time.time()
                if now >= next_ping:
                    ws.send("2"); next_ping = now + ping
                if now >= next_ask:
                    ask(); next_ask = now + resend
                m = ws.recv(1.0)
                if not m or not m.startswith("42"):
                    continue
                tries = 0
                try:
                    arr = json.loads(m[2:])
                except ValueError:
                    continue
                if len(arr) > 1 and arr[0] == "update" and isinstance(arr[1], dict) \
                        and arr[1].get("actionType") == 4 and isinstance(arr[1].get("url"), str):
                    j = arr[1]
                    ks = re.match(r"https://kinescope\.io/embed/[A-Za-z0-9_-]+(?=$|[?#/])", j["url"])
                    if ks:
                        if j.get("state") in (None, "", "webinar"):   # any other state: a clip shown before or after it
                            return {"embed": ks.group(0)}
                        continue
                    h = re.match(r".*/player/(.*)/", j["url"])   # the hash holds a "/" (two parts): keep
                    if h:
                        return {"hash": h.group(1), "start": int(j.get("videoTimestamp") or 0),
                                "offset": int(j.get("videoOffset") or 0)}
        except (OSError, EOFError, ValueError, RoomError):
            tries += 1
            if tries > reconnects:
                raise RoomError("room_err_gc_socket")
            stop.wait(3)
        finally:
            if ws: ws.close()
    return None


def gc_auto_segments(origin: str, video: dict, cookie_header: str, stop, hosts=None, get=None,
                     pause: float = 1.5, attempts: int = 12):
    """(list of (segment address, seconds)) for the whole auto-webinar video, about 480p.
    `get(url, headers)` -> (status, bytes) is replaceable for tests. RoomError('room_err_gc_info') on failure."""
    get = get or (lambda u, h: _http(u, headers=h, timeout=30))
    hdr = {"Referer": origin + "/", "Origin": origin}
    # Some schools send the hash as "<32>/<32>" and their video server answers 500 to it but serves the first part
    # alone (found 2026-11-26); others want both parts. Ask the school for each form, whole one first.
    paths = []
    for h in dict.fromkeys((video["hash"], video["hash"].split("/")[0])):
        q = "/pl/fileservice/api/aw-master?" + urllib.parse.urlencode(
            {"hash": h, "start": video["start"], "timeoffset": video["offset"]})
        try:
            st, body = get(origin + q, dict(hdr, Cookie=cookie_header) if cookie_header else hdr)
        except OSError:
            continue
        path = body.decode("utf-8", "replace").strip()
        if st == 200 and path.startswith("/api/autoweb/"):
            paths.append(path)
    if not paths:
        raise RoomError("room_err_gc_info")
    master = ""
    for n in range(attempts):                               # the servers answer 503 now and then: try others
        if stop.is_set():
            raise RoomError("room_err_gc_info")
        base = (hosts or GC_MASTER_HOSTS)[n % len(hosts or GC_MASTER_HOSTS)]
        cdn = GC_CDN_ORDERS[n % len(GC_CDN_ORDERS)]
        for path in paths:
            try:
                st, body = get(f"{base}{path}&cdn-list={cdn}&v={int(time.time() * 1000)}", hdr)
            except OSError:
                continue
            if st == 200 and b"#EXTM3U" in body[:50]:
                master = body.decode("utf-8", "replace"); mbase = base; break
        if master:
            break
        stop.wait(pause)
    if not master:
        raise RoomError("room_err_gc_info")
    cands, lines = [], [l.strip() for l in master.splitlines()]
    for i, ln in enumerate(lines):
        m = re.search(r"RESOLUTION=\d+x(\d+)", ln) if ln.startswith("#EXT-X-STREAM-INF") else None
        if m and i + 1 < len(lines) and lines[i + 1] and not lines[i + 1].startswith("#"):
            cands.append((int(m.group(1)), urllib.parse.urljoin(mbase + "/", lines[i + 1])))
    if not cands:
        raise RoomError("room_err_gc_info")
    ok = [c for c in cands if c[0] <= 480]
    height = max(c[0] for c in ok) if ok else min(c[0] for c in cands)     # 480p like everywhere else
    media = next(u for h, u in cands if h == height)
    info_url = media.replace("/get-media-playlist", "/get-video-info", 1)
    try:
        st, body = get(info_url, hdr)
        data = json.loads(body.decode("utf-8", "replace"))["data"]
    except (OSError, ValueError, KeyError, TypeError):
        raise RoomError("room_err_gc_info")
    host, urls = data.get("host"), data.get("urls")
    if st != 200 or not host or not isinstance(urls, list) or not urls:
        raise RoomError("room_err_gc_info")
    segs = [("https://" + host + u["url"], float(u.get("dur") or 0)) for u in urls
            if isinstance(u, dict) and isinstance(u.get("url"), str)]
    if not segs:
        raise RoomError("room_err_gc_info")
    return segs


def gc_auto_playlist(segs) -> str:
    """A finished HLS playlist (ends with ENDLIST) for the recorder."""
    out = ["#EXTM3U", "#EXT-X-VERSION:3", "#EXT-X-TARGETDURATION:%d" % (int(max(d for _, d in segs)) + 1),
           "#EXT-X-MEDIA-SEQUENCE:0"]
    for u, d in segs:
        out += ["#EXTINF:%.3f," % d, u]
    return "\n".join(out + ["#EXT-X-ENDLIST", ""])


def room_signin(link: str, jar=None):
    """Sign in the way the room page does (POST authorize, then loadInitData).
    Returns (room address, connection values from the room). The viewer's name,
    e-mail and phone come from the link itself and are never logged.
    `jar` (a CookieJar, optional) receives the room's session: a video from the room's own storage needs it."""
    room, q = room_split_link(link)
    jar = http.cookiejar.CookieJar() if jar is None else jar
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    op.addheaders = [("User-Agent", UA)]

    def call(url, data=None):
        req = urllib.request.Request(url, headers={"Referer": room})
        if data is not None:                 # only the page's own AJAX calls carry this header;
            req.data = urllib.parse.urlencode(data).encode()   # on a page request it gives a 404
            req.add_header("X-Requested-With", "XMLHttpRequest")
            req.add_header("Content-Type", "application/x-www-form-urlencoded")
        try:
            with op.open(req, timeout=30) as r:
                return r.status, r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            try:
                return e.code, e.read().decode("utf-8", "replace")
            finally:
                e.close()
        except OSError:
            raise RoomError("room_err_setup")

    call(room + "?" + urllib.parse.urlencode(q))       # first visit sets the session cookie
    st, _ = call(room + "authorize?_csrf=", {f: q.get(f, "") for f in ROOM_FIELDS})
    if st != 200:
        raise RoomError("room_err_signin")
    st, page = call(room)
    if st != 200:
        raise RoomError("room_err_signin")
    if "btnLogin" in page and "login-form" in page:
        raise RoomError("room_err_closed")
    m = re.search(r"ssid:\s*'([^']+)'", page)
    st, body = call(room + "loadInitData", {"_csrf": "", "ssid": m.group(1) if m else "", "lang": 1})
    try:
        init = json.loads(body)
    except ValueError:
        init = None
    if st != 200 or not isinstance(init, dict):
        raise RoomError("room_err_setup")
    return room, init


class WS:
    """Minimal WebSocket client (text frames only) - no extra package needed."""

    def __init__(self, url, origin, timeout=20):
        p = urllib.parse.urlparse(url)
        port = p.port or (443 if p.scheme == "wss" else 80)
        raw = socket.create_connection((p.hostname, port), timeout=timeout)
        self.s = (ssl.create_default_context().wrap_socket(raw, server_hostname=p.hostname)
                  if p.scheme == "wss" else raw)
        key = base64.b64encode(os.urandom(16)).decode()
        path = p.path + ("?" + p.query if p.query else "")
        self.s.sendall((f"GET {path} HTTP/1.1\r\nHost: {p.netloc}\r\nUpgrade: websocket\r\n"
                        f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
                        f"Sec-WebSocket-Version: 13\r\nOrigin: {origin}\r\nUser-Agent: {UA}\r\n\r\n"
                        ).encode())
        head = b""
        while b"\r\n\r\n" not in head:
            c = self.s.recv(1)
            if not c:
                raise EOFError
            head += c
        if b" 101 " not in head.split(b"\r\n")[0]:
            raise OSError("websocket refused")

    def _read(self, n):
        buf = b""
        while len(buf) < n:
            c = self.s.recv(n - len(buf))
            if not c:
                raise EOFError
            buf += c
        return buf

    def send(self, data, opcode=1):
        data = data.encode() if isinstance(data, str) else data
        mask, n = os.urandom(4), len(data)
        hdr = bytes([0x80 | opcode])
        hdr += (bytes([0x80 | n]) if n < 126 else
                b"\xfe" + struct.pack(">H", n) if n < 65536 else b"\xff" + struct.pack(">Q", n))
        self.s.sendall(hdr + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def recv(self, timeout):
        """One text message, None on timeout, EOFError when the other side closed."""
        self.s.settimeout(timeout)
        msg = b""
        while True:
            try:
                b1, b2 = self._read(2)
            except socket.timeout:
                return None
            op, n = b1 & 0x0F, b2 & 0x7F
            self.s.settimeout(20)       # a frame has started: do not cut it off half way
            if n == 126:
                n = struct.unpack(">H", self._read(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._read(8))[0]
            payload = self._read(n)
            if op == 9:
                self.send(payload, 10)
            elif op == 8:
                raise EOFError
            elif op in (0, 1, 2):
                msg += payload
                if b1 & 0x80:
                    return msg.decode("utf-8", "replace")
            self.s.settimeout(timeout)

    def close(self):
        try: self.s.close()
        except OSError: pass


def room_open_channel(init: dict, origin: str, ws_base: str = ROOM_WS):
    """Open the room's Socket.IO v2 channel. Returns (ws, ping seconds)."""
    q = urllib.parse.urlencode({
        "ssid": init.get("ssid", ""), "ssign": init.get("ssign", ""),
        "roomid": init.get("roomid", ""), "group": init.get("groupid", ""),
        "ticketid": init.get("ticketId", ""), "campid": init.get("campid", ""),
        "EIO": "3", "transport": "websocket"})
    ws = WS(f"{ws_base}/socket.io/?{q}", origin)
    first = ws.recv(15) or ""
    if not first.startswith("0"):
        ws.close(); raise RoomError("room_err_channel")
    ws.send("40")                                   # join the default namespace
    return ws, json.loads(first[1:]).get("pingInterval", 25000) / 1000.0


def room_wait_for_stream(init, origin, stop, ws_base=ROOM_WS, on_state=None, reconnects=5, info=None):
    """Wait on the live channel until the room is on air with a video address.
    Returns (video type, address, title), or None if `stop` was set first.
    `info` (a dict, optional) gets info["on_air_at_join"] = True when the very first message from the room already said
    "on air": the broadcast had begun before we came, so its beginning cannot be recorded."""
    state, tries, first_msg = {}, 0, True
    while not stop.is_set():
        ws = None
        try:
            ws, ping = room_open_channel(init, origin, ws_base)
            next_ping = time.time() + ping
            while not stop.is_set():
                if time.time() >= next_ping:
                    ws.send("2"); next_ping = time.time() + ping
                m = ws.recv(1.0)
                if not m or not m.startswith("42"):
                    continue
                try:
                    arr = json.loads(m[2:])
                except ValueError:
                    continue
                if arr and arr[0] in ("welcome", "newsettings") and len(arr) > 1 \
                        and isinstance(arr[1], dict):
                    room = arr[1].get("room", arr[1])
                    if isinstance(room, dict):
                        state.update(room)
                    if on_state:
                        on_state(state)
                    if state.get("online") and state.get("hangoutsUrl"):
                        if info is not None:
                            info["on_air_at_join"] = first_msg
                        return (state.get("videoType") or "", state["hangoutsUrl"],
                                state.get("title") or "")
                    first_msg = False
                tries = 0
        except (OSError, EOFError, ValueError, RoomError):
            tries += 1
            if tries > reconnects:
                raise RoomError("room_err_channel")
            stop.wait(3)
        finally:
            if ws: ws.close()
    return None


def vk_page_url(ref: str) -> str:
    """The room's VK setting -> an address yt-dlp understands, or ''. Accepts a full VK address
    (video_ext.php?oid=..&id=.. , /video-1_2 , /live-1_2) or a bare 'oid_id' pair."""
    ref = (ref or "").strip().replace("&amp;", "&")
    if ref.startswith("//"):
        ref = "https:" + ref
    if re.match(r"https?://([a-z0-9-]+\.)*(vk\.com|vk\.ru|vkvideo\.ru)/", ref, re.I):
        # The room's player-page form (video_ext.php?oid=..&id=..&hash=..) is NOT read by yt-dlp ("Unable to extract
        # player params": VK serves a new page without playerParams), but the same video as /video<oid>_<id>?hash=..
        # is (tested 2026-11-20 on a running live broadcast). Other VK addresses are passed on unchanged.
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(ref).query)
        if "video_ext.php" in ref and q.get("oid") and q.get("id"):
            key = (q.get("hash") or [""])[0]
            return "https://vk.com/video%s_%s" % (q["oid"][0], q["id"][0]) + ("?hash=" + key if key else "")
        return ref
    m = re.match(r"vk\s*:\s*(\d+)\s*,\s*(-?\d+)\s*,\s*\d*\s*,\s*([0-9a-f]+)\s*$", ref, re.I)
    if m:                                             # the room's own form: "vk: <id>,<owner>,<n>,<hash>"
        return "https://vk.com/video%s_%s?hash=%s" % (m.group(2), m.group(1), m.group(3))
    m = re.search(r"oid=(-?\d+)&id=(\d+)", ref) or re.search(r"(?:video|live)?(-?\d+)_(\d+)", ref)
    return "https://vk.com/video%s_%s" % (m.group(1), m.group(2)) if m else ""


def vk_link_page(link: str) -> str:
    """A VK video or live-broadcast link that a person pasted -> the address the engine reads, else ''."""
    link = (link or "").strip()
    u = urllib.parse.urlsplit(link)
    if u.scheme.lower() not in ("http", "https") or not re.search(r"(^|\.)(vk\.com|vk\.ru|vkvideo\.ru)$", u.hostname or ""):
        return ""
    q = urllib.parse.parse_qs(u.query)
    key = (q.get("hash") or [""])[0]
    if "video_ext.php" in u.path:
        return vk_page_url(link) if q.get("oid") and q.get("id") else ""
    m = re.search(r"(?:video|live)(-?\d+_\d+)", urllib.parse.unquote(link))
    return "https://vk.com/video" + m.group(1) + ("?hash=" + key if key else "") if m else ""


def refuse_live(info, incomplete=False):
    """yt-dlp match_filter for VK on the main screen: a running broadcast has no progress and no Stop there."""
    if info.get("is_live"):
        raise RuntimeError("webinar broadcast page")           # _diagnose sends the user to "Record a webinar"
    return None


def vk_wait_for_live(page: str, stop, cookiefile: str = "", interval: float = 15.0, resolve=None, log=None):
    """Wait until the VK video at `page` can be recorded: (playlist address, info) or None when `stop` is set.
    info: title, is_live, duration, late (it was already on air at the first answer).
    A link that VK never answers for raises room_err_vk_link; after one answer, errors only mean "ask again"."""
    resolve = resolve or (lambda p, c, info: vk_stream_url(p, c, info_out=info, upcoming_ok=True))
    log = log or (lambda m: None)
    answered, failures, tries = False, 0, 0
    while not stop.is_set():
        tries += 1
        url, info = "", {}
        # without a login file first; with it when VK refuses, and now and then while there is no picture
        for c in ("", cookiefile) if cookiefile else ("",):
            info = {}
            try:
                url = resolve(page, c, info)
            except (RoomError, StreamOver):
                continue
            if url or tries % 8:
                break
        if url:
            info["late"] = not answered and info.get("is_live") is not False
            return url, info
        if "title" in info:
            answered = True
        elif not answered:
            failures += 1
            if failures >= 8:
                raise RoomError("room_err_vk_link")
        if tries % 20 == 1:
            log("   VK: the broadcast has not begun yet")
        stop.wait(interval)
    return None


def vk_stream_url(ref: str, cookiefile: str = "", live_only: bool = False, info_out=None, upcoming_ok: bool = False) -> str:
    """A VK video or live broadcast -> its HLS playlist address (through yt-dlp, no download).
    Certificates are checked like everywhere else in the program (truststore + no-certifi); a login
    file is used only when it holds VK cookies. Every failure is room_err_vk (the real reason is not shown).
    live_only=True (used while recording): a video that is no longer a live stream raises StreamOver -
    the broadcast has ended."""
    page = vk_page_url(ref)
    if not page:
        raise RoomError("room_err_vk")
    opts = {"quiet": True, "no_warnings": True, "noplaylist": True, "socket_timeout": 30,
            "compat_opts": {"no-certifi"}}
    if upcoming_ok:                                  # not begun yet: VK gives the title and no picture
        opts["ignore_no_formats_error"] = True
    try:
        if cookiefile and any(re.search(r"(^|\.)(vk\.com|vk\.ru|vkvideo\.ru)$", d) for d in cookie_domains(cookiefile)):
            opts["cookiefile"] = widen_vk_cookies(cookiefile)
    except Exception:
        pass
    try:
        import yt_dlp
        try:
            with yt_dlp.YoutubeDL(opts) as y:
                info = y.extract_info(page, download=False)
        except Exception:
            if not opts.pop("cookiefile", None):
                raise
            # a saved login that VK no longer accepts must not block a video that is open to everyone
            with yt_dlp.YoutubeDL(opts) as y:
                info = y.extract_info(page, download=False)
    except Exception:
        raise RoomError("room_err_vk")
    if info_out is not None:                         # what the caller may want to know: still live? how long?
        info_out.update(is_live=info.get("is_live"), duration=info.get("duration"), title=info.get("title") or "")
    if live_only and info.get("is_live") is False:
        raise StreamOver()
    fmts = [f for f in (info.get("formats") or [info])
            if ".m3u8" in (f.get("url") or "") or "m3u8" in (f.get("protocol") or "")]
    if not fmts:
        if upcoming_ok:
            return ""
        raise RoomError("room_err_vk")
    for f in fmts:                                    # a master playlist: the recorder picks the best stream
        if (f.get("manifest_url") or "").startswith("http"):
            return f["manifest_url"]
    fit = [f for f in fmts if 0 < (f.get("height") or 0) <= 480]      # 480p like everything else; else the lowest
    if fit:
        return max(fit, key=lambda f: (f.get("height") or 0, f.get("tbr") or 0))["url"]
    return min(fmts, key=lambda f: (f.get("height") or 10 ** 6, f.get("tbr") or 10 ** 6))["url"]


LIVE_SOUND_GRACE = 30.0        # a live broadcast with separate sound: how long the sound may still arrive after the picture has ended
VK_FULL_WAIT_MIN = 240        # (owner's decision 2026-11-20: VK needed 3 h 20 min to publish the full recording) how long (minutes) a finished VK broadcast is waited for the platform's full recording


def vk_full_recording_url(ref: str, min_seconds: float, cookiefile: str = "", margin: float = 30.0):
    """(playlist address, length in seconds) of the platform's FULL recording of a finished VK broadcast, or None while it is
    not ready: VK still shows a live stream, answers "no video formats" (it is still processing), or the video is not longer
    than what was recorded live (+ `margin` seconds)."""
    got = {}
    try:
        url = vk_stream_url(ref, cookiefile, info_out=got)
    except (RoomError, StreamOver):
        return None
    dur = got.get("duration") or 0
    if got.get("is_live") is False and dur >= min_seconds + margin:
        return url, dur
    return None


def vk_wait_for_full(ref, min_seconds, stop, resolve=None, max_wait=VK_FULL_WAIT_MIN * 60.0, interval=180.0, log=None,
                     progress=None):
    """Ask again every `interval` seconds until the full recording is ready: (address, length), or None after `max_wait`
    seconds or when `stop` is set. `resolve(ref, min_seconds)` defaults to vk_full_recording_url.
    progress(checks_done, seconds_waited) is called after every unsuccessful check (the window shows the time waited)."""
    resolve = resolve or vk_full_recording_url
    log = log or (lambda m: None)
    t0 = time.time()
    end, tries = t0 + max_wait, 0
    while not stop.is_set():
        tries += 1
        try:
            got = resolve(ref, min_seconds)
        except Exception:                                   # one odd answer must not end a 4-hour wait
            got = None
        if got:
            log(f"   VK has published the full recording ({fmt_hms(got[1])}), after {tries} check(s)")
            return got
        if time.time() + interval > end:
            log(f"   VK did not publish the full recording within {int(max_wait // 60)} minutes")
            return None
        if progress:
            try: progress(tries, time.time() - t0)
            except Exception: pass
        stop.wait(interval)
    return None


def is_disk_setting(ref) -> bool:
    """A video kept in the webinar room's own storage: "disk: <video>|<folder>"."""
    return bool(re.match(r"\s*disk\s*:", str(ref or ""), re.I))


def bizon_disk_stream(ref: str, room: str, roomid: str, jar, timeout: float = 30.0) -> str:
    """"disk: <video>|<folder>" (found 2026-11-30, video type "other") -> the video's playlist address.
    The room answers <room server>/room/*/stream/diskfile/<room id>?v=<video> (the asterisk is part of the address) with a
    redirect to its player page; that page's own address says where the video lies. `jar` = the session of our entry."""
    m = re.match(r"\s*disk\s*:\s*([A-Za-z0-9_-]{6,})\s*(?:\||$)", ref or "", re.I)
    if not m or not roomid:
        raise RoomError("room_err_stream")
    p = urllib.parse.urlsplit(room)
    url = "%s://%s/room/*/stream/diskfile/%s?v=%s" % (p.scheme, p.netloc,
                                                      urllib.parse.quote(str(roomid), safe=":"), m.group(1))
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    try:
        with op.open(urllib.request.Request(url, headers={"User-Agent": UA, "Referer": room}), timeout=timeout) as r:
            player = urllib.parse.urlsplit(r.geturl())
    except (OSError, ValueError):
        raise RoomError("room_err_stream")
    q = dict(urllib.parse.parse_qsl(player.query))
    path = q.get("nimble_path", "")
    # the player's own defaults for a missing server / domain
    host = "%s.%s" % (q.get("server") or "s1", q.get("streamBaseDomain") or "stream.bizon365.ru")
    if (not player.path.endswith("/player/bizon/live.html")             # e.g. the "not signed in" page
            or not re.fullmatch(r"/[\w./:%-]+", path) or ".." in path
            or not re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z]{2,}", host, re.I)):
        raise RoomError("room_err_stream")
    return "https://%s%s/playlist.m3u8" % (host, path)


def stream_from_setting(video_type: str, ref: str, fetch=None, vk_resolve=None, referer: str = "", disk=None) -> str:
    """The room's video setting -> an HLS playlist address. Rutube (live), VK (through yt-dlp), Kinescope,
    the room's own storage (`disk(ref)`) and direct .m3u8 addresses; other kinds raise RoomError('room_err_type')."""
    fetch = fetch or (lambda u: _http(u)[1].decode("utf-8", "replace"))
    ref = (ref or "").strip()
    if disk and is_disk_setting(ref):
        return disk(ref)
    if ref.startswith("//"):
        ref = "https:" + ref
    if ".m3u8" in ref:
        if not ref.lower().startswith(("http://", "https://")):
            raise RoomError("room_err_stream")
        return ref
    vt = (video_type or "").lower()
    if vt == "vk" or re.search(r"(vk\.com|vk\.ru|vkvideo\.ru)/", ref, re.I):
        return (vk_resolve or vk_stream_url)(ref)
    if vt in ("ks", "kinescope") or re.match(r"kinescope\s*:", ref, re.I) or "kinescope.io/" in ref:
        # A room that plays a Kinescope video (found 2026-11-23: "kinescope: <id>", videoType "ks"). The player is domain-locked:
        # its page must be asked for with the room as Referer. The video is an ordinary recording (a whole playlist with an end).
        m = re.search(r"(?:kinescope\s*:|kinescope\.io/(?:embed/)?)\s*([A-Za-z0-9]{10,})", ref, re.I) or re.fullmatch(r"\s*([A-Za-z0-9]{10,})\s*", ref)
        if not m:
            raise RoomError("room_err_stream")
        got = kinescope_stream("https://kinescope.io/embed/" + m.group(1), referer or "https://kinescope.io/")
        if not got:
            raise RoomError("room_err_stream")
        return got[0]
    if not vt and (re.fullmatch(r"[0-9a-f]{32}", ref) or "rutube.ru" in ref):
        vt = "rutube"
    if vt != "rutube":
        raise RoomError("room_err_type", vt=vt or "?")
    m = re.search(r"[0-9a-f]{32}", ref)
    if not m:
        raise RoomError("room_err_stream")
    try:
        j = json.loads(fetch("https://rutube.ru/api/play/options/%s/?no_404=true&referer=%s"
                             % (m.group(0), urllib.parse.quote("https://rutube.ru/", safe=""))))
    except (ValueError, OSError):
        raise RoomError("room_err_stream")
    b = j.get("video_balancer") or {}
    u = b.get("m3u8") or b.get("default")
    if not u:
        hls = (j.get("live_streams") or {}).get("hls") or []
        u = hls[0].get("url") if hls and isinstance(hls[0], dict) else ""
    if not u:
        raise RoomError("room_err_stream")
    return u


def hls_parse(text: str, base: str) -> dict:
    """A media playlist -> {'segments': [(number, address, seconds)], 'endlist': bool,
    'init': address or ''}. The number is the segment's own sequence number."""
    seq, segs, dur, end, init, enc = 0, [], 0.0, False, "", False
    rng, ends = "", {}                  # a pending EXT-X-BYTERANGE "length[@offset]", and the end of the last range of each file

    def with_range(url, spec, last_ends):
        m = re.match(r"\s*(\d+)(?:@(\d+))?", spec or "")
        if not m:
            return url
        start = int(m.group(2)) if m.group(2) is not None else last_ends.get(url, 0)
        last_ends[url] = start + int(m.group(1))
        return "%s#bytes=%d-%d" % (url, start, start + int(m.group(1)) - 1)
    for ln in (l.strip() for l in text.splitlines()):
        if not ln:
            continue
        if ln.startswith("#EXT-X-MEDIA-SEQUENCE:"):
            try: seq = int(ln.split(":", 1)[1])
            except ValueError: pass
        elif ln.startswith("#EXT-X-ENDLIST"):
            end = True
        elif ln.startswith("#EXT-X-KEY:"):
            m = re.search(r"METHOD=([A-Z0-9-]+)", ln)
            if m and m.group(1) != "NONE":
                enc = True                                           # encrypted pieces: the program cannot (and must not) read them
        elif ln.startswith("#EXT-X-MAP:"):
            m = re.search(r'URI="([^"]+)"', ln)
            if m:
                init = urllib.parse.urljoin(base, m.group(1))
                b = re.search(r'BYTERANGE="([^"]+)"', ln)
                if b:
                    init = with_range(init, b.group(1), ends)
        elif ln.startswith("#EXT-X-BYTERANGE:"):
            rng = ln.split(":", 1)[1]
        elif ln.startswith("#EXTINF:"):
            try: dur = float(ln[8:].split(",")[0])
            except ValueError: dur = 0.0
        elif not ln.startswith("#"):
            url = urllib.parse.urljoin(base, ln)
            if url.lower().startswith(("http://", "https://")):    # never file:// or ftp://
                segs.append((seq + len(segs), with_range(url, rng, ends) if rng else url, dur))
            dur, rng = 0.0, ""
    return {"segments": segs, "endlist": end, "init": init, "encrypted": enc}


def _hls_sound_tracks(text: str, base: str) -> dict:
    """For a master playlist: {audio group name: address} of the sound tracks that are a SEPARATE playlist. A group without
    an address means the sound is inside the picture stream."""
    groups = {}
    for ln in (l.strip() for l in text.splitlines()):
        if ln.startswith("#EXT-X-MEDIA:") and "TYPE=AUDIO" in ln:
            gid, uri = re.search(r'GROUP-ID="([^"]*)"', ln), re.search(r'[:,]URI="([^"]+)"', ln)
            if gid:
                groups.setdefault(gid.group(1), []).append(
                    ("DEFAULT=YES" in ln, urllib.parse.urljoin(base, uri.group(1)) if uri else ""))
    tracks = {}
    for name, items in groups.items():
        main = [u for default, u in items if default]
        if main:
            address = main[0]                                    # the sound a player takes by itself
        else:
            address = items[0][1] if all(u for _, u in items) else ""
        if address:
            tracks[name] = address
    return tracks


def hls_variant_audio(text: str, base: str, variant: str) -> str:
    """The address of the separate sound track that belongs to the stream `variant` of this master playlist, '' if its
    sound is inside it. (Found 2026-11-26: a Kinescope room sends the sound separately; recording only the picture
    gave a silent video.)"""
    tracks, lines = _hls_sound_tracks(text, base), [l.strip() for l in text.splitlines()]
    for i, ln in enumerate(lines):
        if ln.startswith("#EXT-X-STREAM-INF"):
            group = re.search(r'[:,]AUDIO="([^"]*)"', ln)
            for nxt in lines[i + 1:]:
                if nxt and not nxt.startswith("#"):
                    if group and urllib.parse.urljoin(base, nxt) == variant:
                        return tracks.get(group.group(1), "")
                    break
    return ""


def hls_best_variant(text: str, base: str, max_height: int = 480, muxed_only: bool = False) -> str:
    """For a master playlist: the address of the stream to record, else ''. Like every download in this program the
    recording is made in 480p (owner's rule, 2026-11-20: a webinar in 720p was 8 GB for 3 hours, in 480p it is about 3 GB):
    the sharpest stream that is not higher than `max_height`; if every stream is higher, the lowest one; if the playlist
    names no picture sizes, the highest bandwidth up to 1.6 Mbit/s, else the lowest bandwidth.
    muxed_only=True looks only at streams that carry their own sound."""
    items, lines = [], [l.strip() for l in text.splitlines()]
    separate = _hls_sound_tracks(text, base) if muxed_only else {}
    for i, ln in enumerate(lines):
        if ln.startswith("#EXT-X-STREAM-INF"):
            group = re.search(r'[:,]AUDIO="([^"]*)"', ln)
            if group and group.group(1) in separate:
                continue
            if separate and "RESOLUTION=" not in ln:             # beside separate sound, this is a sound-only stream
                continue
            m = re.search(r"BANDWIDTH=(\d+)", ln)
            r = re.search(r"RESOLUTION=\d+x(\d+)", ln)
            for nxt in lines[i + 1:]:
                if nxt and not nxt.startswith("#"):
                    items.append((int(r.group(1)) if r else 0, int(m.group(1)) if m else 0,
                                  urllib.parse.urljoin(base, nxt)))
                    break
    if not items:
        return ""
    known = [x for x in items if x[0]]
    if known:
        fit = [x for x in known if x[0] <= max_height]
        return (max(fit, key=lambda x: (x[0], x[1])) if fit else min(known, key=lambda x: (x[0], x[1])))[2]
    fit = [x for x in items if x[1] <= 1_600_000]
    return (max(fit, key=lambda x: x[1]) if fit else min(items, key=lambda x: x[1]))[2]


def unique_path(folder: str, stem: str, ext: str) -> str:
    """folder/stem.ext, or 'stem (1).ext', 'stem (2).ext' ... - an existing file is never overwritten."""
    out, n = os.path.join(folder, stem + ext), 1
    while os.path.exists(out):
        out = os.path.join(folder, f"{stem} ({n}){ext}"); n += 1
    return out


def sound_beside(ts: str) -> str:
    """The separate sound file of a raw recording ("name.ts" -> "name (sound).ts"), '' if there is none."""
    stem, ext = os.path.splitext(ts)
    other = stem + " (sound).ts"
    return other if ext.lower() == ".ts" and os.path.isfile(other) else ""


# leftovers of an unfinished download: partial files and the unmerged video/audio pieces yt-dlp names "name.f137.mp4"
_UNFINISHED = re.compile(r"\.(part|ytdl|temp|tmp)$|\.part-Frag\d+$|\.temp\.[A-Za-z0-9]+$", re.I)
_PIECE = re.compile(r"^(.+)\.f((?:\d+|audio|video|hls|dash)[\w.-]*)\.[A-Za-z0-9]+$", re.I)
_SURE_PIECE = re.compile(r"\d{3}|audio|video|hls|dash", re.I)      # no lesson is called that
KEEP_PART_BYTES = 20 * 1024 * 1024      # an interrupted stream recording this large is kept


def _is_stream_recording(path: str) -> bool:
    """An unfinished ".part" that plays as it is (MPEG-TS, what a live recording writes): never thrown away."""
    try:
        if not path.lower().endswith(".part") or os.path.getsize(path) < KEEP_PART_BYTES:
            return False
        with open(path, "rb") as f:
            head = f.read(377)
    except OSError:
        return False
    return len(head) == 377 and head[0] == head[188] == head[376] == 0x47


def _is_piece(name: str, names: list, complete: bool) -> bool:
    """An unmerged picture / sound piece "title.f137.mp4" that must not be handed to the user.
    After a download that SUCCEEDED it is junk only when the merged "title.mp4" lies beside it - a lesson may simply be
    called "Lesson.f2". After a FAILED one (or in a leftover folder) every typical piece goes, also when it is alone:
    delivered, it would be a video without sound."""
    m = _PIECE.match(name)
    if not m:
        return False
    stem = m.group(1)
    if complete:
        return any(os.path.splitext(o)[0] == stem for o in names if o != name)
    return bool(_SURE_PIECE.match(m.group(2))) or any(o != name and o.startswith(stem + ".") for o in names)


def _deliver(folder: str, dest: str, complete: bool = False):
    """Move every finished file of a hidden download folder into `dest` under a free name, delete the unfinished pieces,
    then remove the folder if it is empty. A file that cannot be moved stays where it is - it is never deleted."""
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return
    sources = {os.path.splitext(f)[0] for f in names if os.path.splitext(f)[1].lower() in (".webm", ".m4a", ".opus", ".ogg", ".mp4")}
    for f in names:
        src = os.path.join(folder, f)
        stem, ext = os.path.splitext(f)
        half_mp3 = ext.lower() == ".mp3" and stem in sources    # the source is removed only after a whole MP3
        try:
            if not complete and _is_stream_recording(src):
                name = os.path.splitext(f[:-len(".part")])[0]
                shutil.move(src, unique_path(dest, name + " (unfinished)", ".ts"))
            elif _UNFINISHED.search(f) or half_mp3 or _is_piece(f, names, complete):
                os.remove(src)
            else:
                stem, ext = os.path.splitext(f)
                shutil.move(src, unique_path(dest, stem, ext))
        except OSError:
            pass
    try:
        os.rmdir(folder)                                        # only succeeds when nothing was left behind
    except OSError:
        pass


def run_into_free_names(o: dict, run):
    """run(options) so that a download never overwrites a file and is never skipped as "already downloaded".
    yt-dlp works in a fresh hidden sub-folder of the destination; afterwards every finished file is moved into the
    destination under a free name: 'view.mp4', 'view (1).mp4', 'view (2).mp4' ... Files that were already there stay
    untouched. A download that fails half way still delivers the files it finished. Returns run's result."""
    tmpl = o.get("outtmpl")
    if not isinstance(tmpl, str):
        return run(o)
    dest, base = os.path.dirname(tmpl), os.path.basename(tmpl)
    try:                                                         # leftovers of a crashed or killed download (older than a day)
        for d in os.listdir(dest):
            q = os.path.join(dest, d)
            if d.startswith(".vdl_") and os.path.isdir(q) and time.time() - os.path.getmtime(q) > 86400:
                _deliver(q, dest)                                # finished videos in it are rescued, not deleted
    except OSError:
        pass
    tmp = os.path.join(dest, ".vdl_" + os.urandom(4).hex())
    os.makedirs(tmp)
    try:
        import ctypes
        ctypes.windll.kernel32.SetFileAttributesW(tmp, 2)        # hidden (Windows only; harmless elsewhere)
    except Exception:
        pass
    o2 = dict(o)
    o2["outtmpl"] = os.path.join(tmp, base)
    ok = False
    try:
        result = run(o2)
        ok = True
        return result
    finally:
        _deliver(tmp, dest, complete=ok)


def fmt_hms(sec: float) -> str:
    sec = int(sec)
    return f"{sec // 3600}:{sec % 3600 // 60:02d}:{sec % 60:02d}"


def room_expected_seconds(res: dict) -> float:
    """The length the recorded file should have: the pieces we got plus the pieces the playlist dropped before we could
    fetch them (their time is a gap in the file: found 2026-11-20, 4 gaps of 2 s made a 5:20 recording 5:28 long)."""
    n = res.get("segments") or 0
    return res.get("seconds", 0.0) + ((res.get("skipped") or 0) * res.get("seconds", 0.0) / n if n else 0.0)


class RoomRecorder:
    """Download a live HLS broadcast into one .ts file, segment by segment.
    The playlist keeps the whole broadcast, so we start at its first segment.
    The end is the #EXT-X-ENDLIST marker, the Stop button (`stop` event), or - the
    stream may simply stop with no marker - `idle_end` seconds without a new segment."""

    def __init__(self, playlist, out_path, stop, log=None, progress=None, fetch=None,
                 workers=8, poll=4.0, idle_end=180.0, retries=5, sleep=None,
                 refresh=None, refresh_every=0.0, refresh_stale=45.0, refresh_timeout=25.0,
                 outage_wait=1800.0, waiting=None, server_wait=90.0, server_budget=300.0,
                 stuck=None, follow_master=False, numbered=False, silent=None, silent_after=60.0, earlier=None):
        self.playlist, self.out, self.stop = playlist, out_path, stop
        # A school's live stream. stuck(): another address when no new pieces arrive (refresh() is used if not given).
        # follow_master: read the main list again on every look (the piece list may be a snapshot that never moves).
        # numbered: the pieces are called seg_<number>.ts and the server keeps the old ones, so the part before the start
        # of the recording (earlier(seconds) reports it) and pieces that left the window are fetched by number.
        # silent(True / False): no new pieces for `silent_after` seconds / they arrive again.
        self.stuck, self.follow_master, self.numbered = stuck, follow_master, numbered
        self.silent, self.silent_after = silent or (lambda on: None), silent_after
        self.earlier = earlier or (lambda seconds: None)
        self._master = ""                      # the main list behind the piece list in use
        # A FINISHED recording keeps all its pieces on the server: a lost connection is waited out (up to `outage_wait`
        # seconds) instead of leaving holes. waiting(True / False) tells the screen. A running broadcast never waits.
        self.outage_wait, self.waiting = outage_wait, waiting or (lambda on: None)
        # A server that answers but keeps failing for one piece gets `server_wait`, all such waits together `server_budget`.
        self.server_wait, self._server_left = server_wait, server_budget
        self._errors = {}                      # address -> why its last request failed
        self._gave_up = False                  # a wait ran out: do not wait again for every following piece
        self.log = log or (lambda m: None)
        self.progress = progress or (lambda n, secs, failed: None)
        self.fetch = fetch or (lambda u: self._net(u))
        self.workers, self.poll, self.idle_end, self.retries = workers, poll, idle_end, retries
        self.sleep = sleep or (lambda s: self.stop.wait(s))
        self.master_checked = False
        # A stream address that expires (VK: about 30 minutes - found 2026-11-20, a recording stopped at 32 minutes
        # because the playlist stopped growing): refresh() returns a new playlist address. It is asked for every
        # `refresh_every` seconds (0 = never on a timer) and whenever no new piece has arrived for `refresh_stale` seconds.
        self.refresh, self.refresh_every, self.refresh_stale = refresh, refresh_every, refresh_stale
        self.refresh_timeout = refresh_timeout   # a slow answer of the platform must not freeze the recording loop
        self.over = False                      # refresh() said the broadcast is over (StreamOver) twice in a row
        self._over_count = 0
        self._resync = False                   # a renewed address may number its pieces differently
        self._seen = deque(maxlen=600)         # paths of the pieces already taken (a renewed address repeats them)

    def _call_refresh(self, ask=None):
        """refresh() in a helper thread: wait at most `refresh_timeout` seconds (and not after Stop), so a slow platform
        cannot hold the loop for minutes while the playlist moves on (found by the B927 review)."""
        box = {}

        def run():
            try:
                box["v"] = (ask or self.refresh)()
            except BaseException as e:
                box["e"] = e
        t = threading.Thread(target=run, daemon=True)
        t.start()
        end = time.time() + self.refresh_timeout
        while t.is_alive() and time.time() < end and not self.stop.is_set():
            t.join(0.3)
        if t.is_alive():
            raise TimeoutError("no answer in time")
        if "e" in box:
            raise box["e"]
        return box.get("v")

    def _renew(self, why, ask=None):
        try:
            new = self._call_refresh(ask)
        except StreamOver:                     # the platform shows the broadcast as finished (asked twice: a pause is not the end)
            self._over_count += 1
            if self._over_count >= 2:
                self.over = True
                self.log("   The broadcast has ended")
            else:
                self.log("   The platform says the broadcast is not live (checking again)")
            return False
        except Exception as e:                 # a failed renewal never stops the recording
            self.log(f"   Could not renew the stream address ({why}): {clean(e)[:100]}")
            return False
        if not new:
            self._over_count = 0               # "no usable address now" is not a second "finished" answer
            return False
        self.playlist, self.master_checked, self._master = new, False, ""
        self._over_count, self._resync = 0, True
        self.log(f"   Stream address renewed ({why})")
        return True

    def _poll_for(self, piece_seconds):
        """How long to wait before asking for the playlist again: short pieces (a school's live stream has 2-second pieces and
        a window of only a few of them) need a quicker look than the default, or pieces drop out of the window unseen."""
        if piece_seconds and piece_seconds > 0:
            return min(self.poll, max(0.5, piece_seconds * 0.5))
        return self.poll

    @staticmethod
    def _numbered(seg):
        """(number in the file name, width, address) of a piece called seg_000123.ts, else None."""
        parts = urllib.parse.urlsplit(seg[1])
        m = re.search(r"/seg_(\d+)\.ts$", parts.path)
        return (int(m.group(1)), len(m.group(1)), parts) if m else None

    def _by_number(self, like, first, last):
        """Pieces numbered first..last-1, made after the pattern of the piece `like` (its number is >= last)."""
        num, width, parts = self._numbered(like)
        shift = num - like[0]                  # file number minus playlist number
        out = []
        for k in range(first, last):
            path = parts.path.rsplit("/", 1)[0] + "/seg_" + str(k + shift).zfill(width) + ".ts"
            out.append((k, urllib.parse.urlunsplit(parts._replace(path=path)), like[2]))
        return out

    def _oldest_kept(self, like):
        """The smallest playlist number the server still has (its number if it has nothing older)."""
        if not self._numbered(like):
            return like[0]
        low = max(0, like[0] - self._numbered(like)[0]) - 1      # nothing at or below this
        high = like[0]                                           # this one is there
        while high - low > 1 and not self.stop.is_set():
            mid = (low + high) // 2
            try:
                self.fetch(self._by_number(like, mid, mid + 1)[0][1])
                high = mid
            except Exception:
                low = mid
        return high

    @staticmethod
    def _net(url):
        st, body = _http(url, timeout=30)
        if st != 200:
            raise HttpStatusError(st)
        return body

    def _segment(self, url):
        for attempt in range(self.retries):
            if self.stop.is_set():                              # Stop must not wait for a dead network
                return None
            try:
                return self.fetch(url)
            except Exception as e:
                self._errors[url] = e
                if attempt + 1 < self.retries:
                    self.sleep(min(2 ** attempt, 8))
        return None

    def _wait_out(self, url):
        """A piece of a finished recording that could not be fetched: keep asking for it. A dead connection is waited out
        up to `outage_wait` (then the recording is ended: `_gave_up`); a server that fails on this piece only briefly.
        Returns its bytes, or None (a clear refusal, Stop, or the longest wait is over)."""
        error = self._errors.get(url)
        if self._gave_up or not connection_problem(error):
            return None
        start, pause, told = time.time(), 5.0, False
        answering = start if server_answered(error) else None      # since when the server has been answering badly
        try:
            while not self.stop.is_set():
                try:
                    data = self.fetch(url)
                except Exception as e:
                    if not connection_problem(e):
                        return None
                    error = e
                    if not server_answered(e):
                        answering = None
                    elif answering is None:
                        answering = time.time()
                else:
                    if told:
                        self.log("   The connection is back")
                    return data
                short = server_answered(error)
                limit = min(self.server_wait, self._server_left) if short else self.outage_wait
                if time.time() - (answering if short and answering else start) >= limit:
                    if short:
                        self.log("   The server keeps failing on this piece: going on without it")
                    else:
                        self._gave_up = True
                        self.log("   Still no connection: ending the recording here")
                    return None
                if not told:
                    told = True
                    self.log("   No answer from the video server (connection lost?): waiting and trying again")
                    self.waiting(True)
                self.sleep(min(pause, max(0.5, limit)))
                pause = min(pause * 2, 30.0)
            return None
        finally:
            if answering is not None:
                self._server_left = max(0.0, self._server_left - (time.time() - answering))
            if told:
                self.waiting(False)

    def run(self) -> dict:
        """Returns {'segments','seconds','failed','reason'}; reason is one of
        'endlist', 'ended' (refresh() reported StreamOver), 'stopped', 'stalled', 'lost' (a finished recording: the connection
        did not come back), 'disk' (the file could not be written: disk full,
        folder gone)."""
        r = {"segments": 0, "seconds": 0.0, "failed": 0, "skipped": 0, "reason": "stalled", "earlier": 0, "elapsed": 0.0}
        start = time.time()
        try:
            self._run(r)
        except OSError as e:
            self.log(f"   Could not write the recording: {clean(e)[:150]}")
            r["reason"] = "disk"
        r["elapsed"] = time.time() - start
        return r

    def _run(self, r):
        done = failed = 0
        secs = 0.0
        nxt = None                          # number of the next segment to download
        todo = deque()
        last_growth = last_ok = last_refresh = time.time()
        gap = self.refresh_stale                # the wait between "no new pieces" renewals grows: 45 s, 90 s, 180 s
        piece = 0.0                             # seconds of the newest piece in the playlist
        reason = "stalled"
        quiet = said_master = False
        with open(self.out, "wb") as f, ThreadPoolExecutor(self.workers) as pool:
            while True:
                if self.stop.is_set():
                    reason = "stopped"; break
                if self.refresh:
                    now = time.time()
                    if self.refresh_every and now - last_refresh >= self.refresh_every:
                        last_refresh = now; self._renew("before it expires")
                    elif now - last_growth >= self.refresh_stale and now - last_refresh >= gap:
                        last_refresh = now; self._renew("no new pieces", self.stuck); gap = min(gap * 2, 180.0)
                endlist = False
                if self.follow_master and self._master:
                    self.playlist, self.master_checked = self._master, False
                try:
                    text = self.fetch(self.playlist).decode("utf-8", "replace")
                    if not self.master_checked:             # a master list: take its best stream
                        self.master_checked = True
                        best = hls_best_variant(text, self.playlist)
                        if best and hls_variant_audio(text, self.playlist, best):
                            # this recorder saves ONE stream: take one that has its own sound, never a silent picture
                            best = hls_best_variant(text, self.playlist, muxed_only=True)
                            if not best:
                                raise RoomError("room_err_audio")
                        if best:
                            if not said_master:
                                said_master = True
                                self.log("   Master playlist; using the best stream")
                            self._master = self.playlist
                            self.playlist = best
                            text = self.fetch(self.playlist).decode("utf-8", "replace")
                    pl = hls_parse(text, self.playlist)
                    last_ok = time.time()
                    if pl.get("encrypted"):
                        raise RoomError("room_err_enc")
                    segs = pl["segments"]
                    if segs and segs[-1][2]:
                        piece = segs[-1][2]
                    if self._resync and segs:                   # right after a renewal: the numbering may have restarted
                        self._resync = False
                        if nxt is not None and segs[-1][0] < nxt:
                            self.log("   The renewed playlist numbers its pieces from the start again: continuing by address")
                            segs = [sg for sg in segs if urllib.parse.urlparse(sg[1]).path not in self._seen]
                            if segs:
                                nxt = segs[0][0]
                    if nxt is None and segs:
                        nxt = segs[0][0]
                        if pl["init"]:                          # without this first part the video cannot be read
                            data = self._segment(pl["init"])
                            if data is None and pl["endlist"]:
                                data = self._wait_out(pl["init"])
                            if data is None and not self.stop.is_set():
                                raise RoomError("room_err_stream")
                            if data: f.write(data)
                        if self.numbered and segs:          # the part before the start, if the server kept it
                            nxt = self._oldest_kept(segs[0])
                            if nxt < segs[0][0]:
                                old = self._by_number(segs[0], nxt, segs[0][0])
                                r["earlier"] = len(old)
                                seconds = sum(sg[2] for sg in old)
                                self.log(f"   The server still has the earlier part ({fmt_hms(seconds)}): it is saved too")
                                self.earlier(seconds)
                    if nxt is not None:
                        fresh = [s for s in segs if s[0] >= nxt]
                        if fresh and fresh[0][0] > nxt and self.numbered and self._numbered(fresh[0]):
                            fresh = self._by_number(fresh[0], nxt, fresh[0][0]) + fresh
                        if fresh and fresh[0][0] > nxt:
                            r["skipped"] += fresh[0][0] - nxt          # pieces the playlist dropped before we got them
                            self.log(f"   Playlist moved on: {fresh[0][0] - nxt} segment(s) skipped")
                        if fresh:
                            todo.extend(fresh); nxt = fresh[-1][0] + 1; last_growth = time.time(); gap = self.refresh_stale
                            for sg in fresh:
                                self._seen.append(urllib.parse.urlparse(sg[1]).path)
                    endlist = pl["endlist"]
                    if endlist:
                        r["total"] = sum(sg[2] for sg in pl["segments"])
                except RoomError:
                    raise
                except Exception as e:
                    if time.time() - last_ok > self.idle_end:
                        self.log(f"   Playlist unreachable for {int(self.idle_end)} s: {clean(e)[:100]}")
                        reason = "stalled"; break
                if quiet and todo:
                    quiet = False
                    self.silent(False)
                elif not quiet and not todo and time.time() - last_growth >= self.silent_after:
                    quiet = True
                    self.silent(True)
                caught_up = bool(todo)
                while todo:
                    if self.stop.is_set():
                        break
                    batch = [todo.popleft() for _ in range(min(len(todo), self.workers * 2))]
                    futs = [pool.submit(self._segment, s[1]) for s in batch]
                    for s, fu in zip(batch, futs):          # written strictly in order
                        data = fu.result()
                        if data is None and endlist:
                            data = self._wait_out(s[1])
                        if data is None and self.stop.is_set():
                            break                # cut short by Stop: not a failure, and nothing is written after the gap
                        if data is None:
                            failed += 1; r["failed"] = failed
                            self.log(f"   Segment {s[0]} could not be downloaded - skipped")
                            if self._gave_up:                       # the connection is gone: no hour of useless tries
                                todo.clear()
                                break
                        else:
                            self._gave_up = False
                            f.write(data); done += 1; secs += s[2]
                            r["segments"], r["seconds"] = done, secs   # survives a later write error
                    self.progress(done, secs, failed)
                    last_ok = time.time()
                if caught_up:
                    last_growth = time.time()      # fetching a long backlog is not silence of the broadcast
                if self.stop.is_set():
                    reason = "stopped"; break
                if self._gave_up:
                    reason = "lost"; break
                if endlist and not todo:
                    reason = "endlist"; break
                if self.over and not todo:         # the last pieces of the finished broadcast are in
                    reason = "ended"; break
                if time.time() - last_growth > self.idle_end:
                    reason = "stalled"; break
                self.sleep(self._poll_for(piece))
        r.update(segments=done, seconds=secs, failed=failed, reason=reason)


# ══════════════════════════════════════════════════════════════
#  5.  WORDING  (English / Russian — every text the user reads)
#  The activity log stays English: it is for the helper, not the user.
# ══════════════════════════════════════════════════════════════
T = {
"en": dict(
    app_title="Universal Video Downloader", ready="All OK", attention="Needs attention",
    lang_switch="Русский",
    step1="1.  Copy the video's address in your browser, then press",
    paste="Paste link", clear="Clear",
    step2="2.  Choose what to save:",
    download="Download video", downloading="Downloading...",
    download_audio="Download sound", mode_video="Video", mode_audio="Sound only (MP3)",
    st_done_audio="Done! The sound is saved as an MP3 file.",
    saved_in="Videos are saved in:", downloads_folder="Downloads",
    open_folder="Open folder", change="Change", pick_folder="Where should videos be saved?",
    more="More:", nav_i_main="Download video", nav_i_scan="Several videos", nav_i_room="Record a webinar",
    nav_i_cookies="Log in to websites", nav_i_details="Details for helper", nav_scan="Several videos on one page", nav_cookies="Log in to websites",
    nav_details="Details for helper", back="←  Back",
    checking="Checking the link...", found="Found: {title}",
    n_videos="{n} videos on this page — all will be downloaded",
    st_ready="Copy a video's address and press “Paste link”.",
    st_ready_scan="Paste the address of the page with the videos and press “Find videos”.",
    st_ready_room="Paste the webinar link and press “Start recording” BEFORE the webinar begins.",
    st_ready_cookies="To download private videos, log in to the website here, once.",
    st_ready_details="For the person who helps: what works, the versions and the log.",
    st_link_ok="The link is fine. Press the blue button “{btn}”.",
    st_starting="Starting...", st_downloading="Downloading...  {pct}%",
    st_downloading_nopct="Downloading...", st_batch="Video {i} of {n}:  {pct}%",
    st_finishing="Almost done — putting the video together...",
    st_finishing_audio="Almost done — making the MP3 file... please wait",
    convert="Convert to MP4", converting="Converting...",
    conv_hint="Recorded a live webinar (a .mkv or .ts file)? Make it a normal MP4:",
    conv_pick="Choose the recording to convert", conv_types="Video files",
    st_converting="Converting to MP4...  {pct}%", st_converting_nopct="Converting to MP4...",
    st_converted="Done! The MP4 file is saved next to the original.",
    st_conv_failed="The conversion did not work. The original file is untouched.",
    nav_room="Record a webinar room", room_title="Record a webinar room",
    room_help="1. Paste the link of a webinar (/room/ or /pl/webinar/show) or of a VK broadcast.\n2. Press “Start recording” BEFORE the webinar begins.\n3. Keep this window open and the computer awake until the message begins with “Done” (laptop: plugged in, lid open). About 1 GB of disk space per hour.\nA live broadcast already on air: its beginning cannot be recorded (a ready recording is saved whole); for VK the program waits up to 4 hours for the full one.\n“Stop and save”: before the broadcast it cancels, later it saves.",
    room_start="Start recording", room_stop="Stop and save", recording="Recording...",
    st_room_signin="Entering the webinar room...",
    st_room_wait="Waiting for the broadcast to begin. Keep this window open.",
    st_room_rec="Recording the broadcast...  recorded so far: {t} (hours:minutes:seconds)",
    st_room_rec_vod="Saving the recorded webinar from its very start...  saved so far: {t} of {total} (hours:minutes:seconds). This is an already finished recording, so it is saved faster than the webinar runs. Do not close this window.",
    st_room_rec_late="Recording...  recorded so far: {t} (hours:minutes:seconds). The broadcast was already on air when the recording started, so its beginning is not in this recording. If this is a VK broadcast, the program will try to fetch the full recording after the end.",
    st_room_wait_full="The broadcast has ended. Waiting for VK's full recording, so that the whole webinar is in the video. Waited: {w}, at most {r} left. You may do other things; keep the laptop plugged in and the lid and this window open. “Stop and save” keeps what is recorded.",
    st_room_getting_full="VK's full recording was found. Downloading it now. Downloaded so far: {t} "
                         "(hours:minutes:seconds). The beginning of the webinar is included. Keep this window open.",
    st_room_checking="Checking the downloaded full recording... For a long video this can take a few minutes. "
                     "Keep this window open.",
    st_room_stopping="Stopping — saving what was recorded...",
    st_room_converting="Making the MP4... For a long recording this can take a few minutes. "
                       "Do not close the window.",
    st_room_cancel="Stopped. Nothing was recorded.",
    st_room_nothing="Nothing could be recorded from this room. The broadcast may not have "
                    "started yet. Try again when the webinar is on air.",
    st_room_done="Done! The recording ({t}) is saved as an MP4 in your download folder.",
    st_room_done_late="Done, but not complete: the beginning is missing, because the broadcast was already on air when the recording started. The recording ({t}) is saved as an MP4 in your download folder.",
    st_room_done_late_nofull="Done, but not complete: the beginning is missing, and VK did not publish its full recording. The recording ({t}) is saved as an MP4. Later your helper can download the full video from VK (paste its address on the main screen).",
    st_room_done_kept="Done! The recording ({t}) is saved as an MP4 in your download folder. "
                      "The unprocessed copy (.ts) was kept too; delete it once the MP4 plays well.",
    st_room_done_skipped="Done, but not complete: some short pieces could not be downloaded (number: {n}), so the video may jump. If the school keeps the recording, record it again. The MP4 and a copy (.ts) are in your download folder.",
    st_room_done_check="Done, but the length of the video ({t}) does not match what was "
                       "downloaded. Check that the MP4 plays to the end. The unprocessed "
                       "copy (.ts) was kept too.",
    st_room_done_stalled="Done, but maybe not complete: the broadcast sent no video for {m} minutes, so the recording ended there. The MP4 ({t}) is in your download folder. The unprocessed copy (.ts) was kept too.",
    dl_close_title="Download in progress",
    dl_close_ask="The program is still working (downloading or making a video). If you close it now, the work stops and the video will not be finished. Close anyway?",
    room_close_title="Recording in progress",
    room_stop_wait_ask="The program is waiting for VK's full recording. If you stop now, the beginning of the webinar will be missing from the video. Stop anyway?",
    room_close_ask="A recording is running. If you close the program now, the recording "
                   "stops and no MP4 is made (VK's full recording is not fetched either). The unprocessed copy (.ts) stays in "
                   "your download folder; “Convert to MP4” can turn it into a video later. Close anyway?",
    room_err_link="This link does not look like a webinar. The address must contain /room/ (a webinar room) or /pl/webinar/show (a school's own webinar page), or be a VK video or live broadcast. Copy the address of the page where the webinar is shown.",
    room_err_gc_page="The webinar page could not be opened. Log in to the school first (“Log in to websites”), then try again. If the school has no password, press the button “The school asks for your name?” on this page.",
    room_err_gc_nostream="No broadcast address: the school has probably not let the program in. If the page asks for a name and e-mail, press “The school asks for your name?”, then “Start recording”. With a password: “Log in to websites”.",
    room_err_gc_socket="No connection to the school's webinar channel, so NOTHING is being recorded. Check the internet and press “Start recording” again. If the webinar time has not passed yet, keep trying and call your helper. (After a webinar has ended, the school no longer shows its video.)",
    room_err_gc_info="The school did not give the video list for this webinar. Wait a minute and try again. If it keeps failing, tell the person who helps you.",
    enter_btn="The school asks for your name?  Enter the room here...",
    enter_btn_site="No password, only your name?  Enter here...",
    enter_title="Enter with your name",
    enter_help="For a page that asks for your name (some also ask for an e-mail) and no password. It is sent only to this school; the program does not keep it.",
    enter_site="Web address of the page (the one you paste):",
    enter_name="Your name (as in the school's form):",
    enter_phone="Your phone (only if the form asks for it; otherwise leave empty):",
    enter_email="Your e-mail (leave empty if the page asks only for a name):",
    enter_err_email="This page also asks for an e-mail. Type the one you registered with and press “Enter” again.",
    enter_consent="I agree: send my name, e-mail and phone (what I typed) to this school and tick its consent boxes (terms, personal data) for me.",
    enter_go="Enter",
    enter_busy="Entering - this can take up to about a minute. Please wait...",
    enter_err_empty="Fill in the web address (it starts with https://) and your name (and a correct e-mail, if you type one), and tick the box.",
    enter_room_in_link="Your details are now in the room link. Press “Start recording”.",
    enter_not_needed="This page needs no entry, so nothing was sent. On “Record a webinar” press “Start recording”.",
    d_webinar="This is a webinar or a live broadcast. Open “Record a webinar” and press “Start recording” (for a live webinar: before it begins).",
    scan_webinar="This is a webinar page, not a list of videos. Open “Record a webinar” and paste the link there.",
    enter_err_form="This page shows no entry form. If you are already inside in your browser, use a login file instead (“Log in to websites”: add-on, log in, “Export”).",
    enter_err_fail="The school did not let the program in. Check the name and the address and try once more. If it fails again, add a login file or ask your helper.",
    enter_err_registered="The school accepted the form, but you are not logged in. It may have sent you an e-mail. Press “Cancel”, open “Log in to websites”: password or login file.",
    enter_ok="Entered {host}. Next: for a video open “Download video”; for a webinar open “Record a webinar” and press “Start recording”.",
    room_err_signin="The room did not let the program in. Open the link in your browser to "
                    "check that it still works. If it does not, ask the school for a new link.",
    room_err_closed="The room still shows its entry form. The link may be old or "
                    "incomplete — copy the whole address again, or ask the school for a new link.",
    room_err_setup="The room did not answer. Check your internet connection and try again.",
    room_err_channel="Could not connect to the room's broadcast. Wait one minute, then press "
                     "“Start recording” again.",
    room_err_type="This room plays its video from a source the program cannot record yet. "
                  "Tell the person who helps you and give them this code: {vt}",
    room_err_vk_link="VK did not open this video. Check the link. A private broadcast needs a login file made on the “Log in to websites” page.",
    room_err_vk="The room plays its video from VK, but the program could not get the video address "
                "from VK. The broadcast may not be available yet, or VK may be asking for a check. "
                "Wait five minutes and press “Start recording” again. If it fails again, tell the "
                "person who helps you.",
    room_err_enc="This broadcast is encrypted (copy-protected). The program cannot record it and does not try to get around the protection. Watch it on the website.",
    room_err_audio="This broadcast sends the sound separately from the picture, and the program cannot record such a running broadcast. If the school publishes the recording later, press “Start recording” again then, or ask your helper.",
    room_err_sound="The sound of this webinar could not be downloaded completely, so the video was not saved. Check the internet and press “Start recording” again.",
    st_room_rec_sound="Saving the sound of the recorded webinar first, then the picture. Please do not close this window.",
    room_stop_ask="Stop the recording now? What is saved so far stays; the rest of the webinar will be missing.",
    room_stop_ask_sound="Stop now? The video is not saved yet: what was downloaded will be thrown away, and you would have to start again. Stop anyway?",
    room_stop_ask_full="Stop now? The part of the full recording downloaded so far will be thrown away; only your own, earlier recording stays. Stop anyway?",
    st_room_done_cut="Done, but not complete: saving stopped before the end ({t} of {total}). To get the whole video, press “Start recording” again. The MP4 and a copy (.ts) are in your download folder.",
    st_room_done_stopped="Done. You stopped the recording, so what came after is not in the video. The MP4 ({t}) is in your download folder.",
    d_disk="The disk is full. Free some space, or choose a folder on another disk (page “Download video”, button “Change”), and try again.",
    st_room_net_wait="No answer from the video server (is the internet connection lost?). The program waits up to 30 minutes and goes on by itself. Keep this window open.",
    st_room_silent="No new video has come from the website for a minute. The program keeps looking for it. Check in the browser that the webinar is still going on. Keep this window open.",
    st_room_rec_earlier="Recording...  saved so far: {t} (hours:minutes:seconds). The webinar had already begun: the earlier part ({e}) was still on the server and is saved too.",
    st_room_done_earlier="Done! The recording ({t}) is saved as an MP4 in your download folder. The part before you pressed Start was taken from the server: check that the beginning is there.",
    st_room_done_short="Done, but almost nothing was recorded: only {t} of video came from the website. Check the webinar in the browser and record it again. The MP4 and a copy (.ts) are in your download folder.",
    st_room_done_noaudio="Done, but WITHOUT SOUND, so this recording is not good. The .ts file in the download folder was kept. Please show this message to your helper.",
    st_room_done_late_gaps="Done, but not complete: the beginning is missing (the broadcast was already on air), and the rest may have gaps or end early. The recording ({t}) is in your download folder; the unprocessed copy (.ts) was kept too.",
    st_done_part="Not all videos were saved: {ok} of {n}. Try again, or ask your helper (page “Details for helper”).",
    room_err_stream="The room gave a link to the video that the program could not open. "
                    "Tell the person who helps you and say the video link did not open.",
    room_err_disk="The recording could not be written. The disk may be full. Free some "
                  "space (about 1 GB per hour of webinar), then press “Start recording” again.",
    room_err_disk_part="The disk is full or the folder cannot be written. What was recorded "
                       "so far is in the file “{name}” in your download folder. Free some "
                       "space, then use “Convert to MP4” on that file.",
    room_err_unexpected="Something in the program failed. Open “Details for helper” and tell "
                        "the person who helps you.",
    st_done="Done! The video is saved.", st_done_n="Done! {ok} of {n} videos saved.",
    st_done_n_audio="Done! {ok} of {n} sound files saved.",
    st_none_saved="None of the videos could be downloaded.",
    left_lt_min="Less than a minute left", left_min="About {n} {unit} left",
    no_link="First copy a video's address in your browser, then press “Paste link”.",
    not_link="What you copied is not a web address. Copy the address from the bar "
             "at the top of the browser.",
    busy="Please wait — a download is already running.",
    wait_lang="Please wait until the download has finished.",
    st_updating="Updating the download engine... This can take a minute.",
    st_updated="Updated. Close the program, open it again, and try once more.",
    st_update_failed="The update did not work. Check the internet connection.",
    st_installing="Installing the helper module (FFmpeg)... This can take a few minutes.",
    st_helper_ready="The helper module (FFmpeg) is installed.",
    st_helper_failed="The helper module (FFmpeg) could not be installed. Ask your helper.",
    act_update="Update now", act_install="Install helper",
    d_youtube="YouTube refused the download. YouTube changes often — updating "
              "the program usually fixes this.",
    d_browser="The browser keeps its logins locked. Set up “Log in to websites” once.",
    d_bot="YouTube wants proof you are a person. Log in to YouTube and set up "
          "“Log in to websites”.",
    d_not_yet="The website gives no video yet. If this is a live broadcast, it may not have started: "
              "try again later.",
    d_cert="Secure-connection problem. Ask your helper to look at “Details for helper”.",
    d_ffmpeg="A helper module (FFmpeg) is missing. Press “Install helper”.",
    d_ffmpeg_audio="The sound file cannot be made yet: the helper module (FFmpeg) is missing. Nothing was downloaded. Press “Install helper”, then press “Download sound” again.",
    page_video_only="This page always saves video, not sound.",
    d_private="This video is private — the website needs to know you are logged in. "
              "Set up “Log in to websites”.",
    d_not_video="This address is not a video page, or this website is not supported.",
    d_no_player="No video was found on this page. Usually it appears only after you log in: open “Log in to websites”. A page that asks only for your name has its own button there. Otherwise the site may not be supported.",
    d_drm="This video is copy-protected (DRM), like films on Netflix. Your login is fine — this program cannot save it and does not try to get around the protection. Watch it on the website or in its app.",
    d_network="No internet connection, or the website is not answering. "
              "Try again in a minute.",
    d_other="Something went wrong. Your helper can see the details under "
            "“Details for helper”.",
    scan_title="Several videos on one page",
    scan_help="For a course lesson or any page with several videos. Copy the page's "
              "address, press “Paste link”, then “Find videos”.",
    find="Find videos", looking="Looking...",
    open_list="Open list file...", list_pick="Choose a .txt or .json file with video links",
    list_loaded="Loaded {n} links from the file. Untick any you don't want, then press "
                "the blue button.",
    list_empty="No web addresses found in that file.",
    scan_list_hdr="Videos found — click a line to tick or untick it",
    tick_all="Tick all", untick_all="Untick all",
    dl_ticked="Download ticked videos", downloading_n="Downloading {n} videos...",
    scan_none="No videos found. If the page needs a login, set up "
              "“Log in to websites” and try again.",
    scan_front="This is the website's front page. Open the lesson or channel you want "
               "and copy that address.",
    scan_found="Found {n} videos. Untick any you don't want, then press “Download ticked videos”. They will be saved in: {folder}.",
    scan_reading="Reading lesson {i} of {n}...",
    room_low_disk="Only {gb} GB are free on the drive where videos are saved. That is enough for about {h} h of webinar (the recording, and then the MP4). If the webinar is longer, press No and free some space. Record anyway?",
    no_page="First copy the page's address, then press “Paste link”.",
    nothing_ticked="Tick at least one video first (click on its line).",
    ck_title="Log in to websites",
    ck_help="Only needed for private videos, paid courses and age-restricted videos. "
            "Do it once — it then works for months. The program finds the exported "
            "file by itself.",
    ck_step1="Install the free browser add-on", ck_btn1="Open add-on page",
    ck_step2="Log in to the websites you use", ck_btn2="Open websites",
    ck_step3="Click the add-on's icon and press “Export”", ck_btn3="I exported it",
    ck_files="Login files found on this computer",
    ck_browse="Choose file...", ck_rescan="Look again", ck_forget="Stop using",
    ck_forget_q="Stop using the login file?\n\nThe file stays on the computer.",
    ck_list_none="   None yet — public videos work without it.",
    ck_sites="{n} websites", ck_imported="Login file found: {name}",
    ck_bad_file="That file is not a login (cookies.txt) file.",
    ck_pick="Choose the cookies.txt file",
    login_btn="Log in with a password",
    login_help="Only for course websites built on GetCourse, a platform many online schools use (the web address has /teach/ in it). Type the e-mail or username and the password you use on that website. They are sent only to that website. The program does not save the password, but it keeps a login file on this computer (remove it with “Log out (delete saved logins)”). It does not work if the website asks for a CAPTCHA (“I am not a robot”) or a code from a text message — then use the login file steps on the “Log in to websites” page.",
    login_title="Log in to a course website",
    login_site="Web address of the lesson page (starts with https://). "
               "It is filled in from the link box - check that it is right:",
    login_email="E-mail or username:", login_pass="Password:",
    login_show="Show the password", login_go="Log in", login_cancel="Cancel",
    login_busy="Logging in - this can take up to about a minute. Please wait...",
    login_ok="Logged in to {host}. For one video, press the blue “Download video” button. For a whole course, open “Several videos”.",
    login_ok_unchecked="Logged in to {host}, but the lesson page could not be opened to check it. Try it: one video - the blue “Download video” button; a whole course - “Several videos on one page”.",
    login_err_empty="Fill in the web address (it starts with https://), the e-mail or username, "
                    "and the password.",
    login_err_https="The web address must start with https:// - the password is never sent "
                    "over an unprotected connection.",
    login_err_address="This web address looks wrong (it contains an @ sign or a space). Copy it again from the "
                       "address bar of your browser.",
    login_err_site="This does not look like a GetCourse course website. Use the login file "
                   "steps on the “Log in to websites” page instead (the steps with “Open add-on page”).",
    login_err_bad="The website did not accept the e-mail or username, or the password.",
    login_err_captcha="The website asks for a check (CAPTCHA) that this program cannot do. "
                       "Use the login file steps on the “Log in to websites” page instead "
                       "(the steps with “Open add-on page”).",
    login_err_verify="The password was accepted, but the lesson page still asks you to log in. "
                     "Check that this lesson is open for your account on the website.",
    login_err_net="Could not reach the website. Check the internet and try again.",
    login_err_disk="The login worked, but the login file could not be saved on this computer "
                   "(disk full or folder not writable).",
    login_err_other="Logging in did not work. Try once more. If it fails again, ask your helper "
                    "to open “Details for helper”.",
    act_login="Log in",
    logout_btn="Log out (delete saved logins)",
    logout_q="Delete the saved logins of these websites?\n\n{hosts}\n\nYou will have to log in "
             "again to download their private lessons.",
    logout_none="There are no saved logins from this window.",
    logout_done="Logged out: the saved logins were deleted.",
    clip_paste="Paste", clip_copy="Copy", clip_cut="Cut", login_site_said="The website said:",
    sites_title="Open a website and log in", sites_open="Open {name}", close="Close",
    dt_title="Details for helper",
    dt_copy_log="Copy the log",
    dt_copied="The log is copied. Paste it into a message with Ctrl+V and send it to the person who helps you.",
    dt_ssl="Certificate check:", ssl_auto="Automatic (Windows certificates)",
    ssl_strict="Strict (certifi)", ssl_skip="Skip the check (last resort)",
    dt_yt="YouTube: try without login first (avoids “page needs to be reloaded”)",
    dt_update="Update download engine", dt_ffmpeg="Install helper module (FFmpeg)",
    dt_log="Activity log", dt_clear_log="Clear log",
    sys_ssl="Secure connections", sys_ffmpeg="Helper module (FFmpeg)",
    sys_cookies="Login file", sys_engine="Download engine", sys_version="Program version",
    sys_ok="working", sys_missing="missing", sys_none="none",
),
"ru": dict(
    app_title="Универсальный загрузчик видео", ready="Исправно", attention="Нужна помощь",
    lang_switch="English",
    step1="1.  Скопируйте адрес видео в браузере и нажмите",
    paste="Вставить ссылку", clear="Очистить",
    step2="2.  Выберите, что сохранить:",
    download="Скачать видео", downloading="Скачиваю...",
    download_audio="Скачать звук", mode_video="Видео", mode_audio="Только звук (файл MP3)",
    st_done_audio="Готово! Звук сохранён в файл MP3.",
    saved_in="Видео сохраняются в папку:", downloads_folder="Загрузки",
    open_folder="Открыть папку", change="Изменить", pick_folder="Куда сохранять видео?",
    more="Ещё:", nav_i_main="Скачать видео", nav_i_scan="Несколько видео", nav_i_room="Записать вебинар",
    nav_i_cookies="Вход на сайты", nav_i_details="Для помощника", nav_scan="Несколько видео на странице", nav_cookies="Вход на сайты",
    nav_details="Для помощника", back="←  Назад",
    checking="Проверяю ссылку...", found="Найдено: {title}",
    n_videos="Видео на странице: {n} — скачаются все",
    st_ready="Скопируйте адрес видео и нажмите «Вставить ссылку».",
    st_ready_scan="Вставьте адрес страницы с видео и нажмите «Найти видео».",
    st_ready_room="Вставьте ссылку на вебинар и нажмите «Начать запись» ДО начала вебинара.",
    st_ready_cookies="Чтобы скачивать закрытые видео, один раз войдите здесь на сайт.",
    st_ready_details="Для помощника: что работает, версии и журнал.",
    st_link_ok="Ссылка в порядке. Нажмите синюю кнопку «{btn}».",
    st_starting="Начинаю...", st_downloading="Скачиваю...  {pct}%",
    st_downloading_nopct="Скачиваю...", st_batch="Видео {i} из {n}:  {pct}%",
    st_finishing="Почти готово — собираю видео...",
    st_finishing_audio="Почти готово — делаю файл MP3... подождите",
    convert="Сделать MP4", converting="Преобразую...",
    conv_hint="Записали прямой эфир (файл .mkv или .ts)? Сделайте из него обычный MP4:",
    conv_pick="Выберите запись для преобразования", conv_types="Видеофайлы",
    st_converting="Преобразую в MP4...  {pct}%", st_converting_nopct="Преобразую в MP4...",
    st_converted="Готово! Файл MP4 сохранён рядом с исходным.",
    st_conv_failed="Преобразовать не получилось. Исходный файл не тронут.",
    nav_room="Записать вебинарную комнату", room_title="Записать вебинарную комнату",
    room_help="1. Вставьте ссылку на вебинар (/room/ или /pl/webinar/show) или на эфир VK.\n2. Нажмите «Начать запись» ДО начала вебинара.\n3. Не закрывайте окно и не давайте компьютеру заснуть, пока не появится «Готово» (ноутбук: в розетке, крышка открыта). Около 1 ГБ на диске на час.\nЕсли прямой эфир уже идёт, начала не записать (готовая запись сохраняется целиком); для VK программа ждёт полную запись до 4 часов.\n«Остановить и сохранить»: до эфира отменяет, потом сохраняет.",
    room_start="Начать запись", room_stop="Остановить и сохранить", recording="Запись...",
    st_room_signin="Захожу в комнату вебинара...",
    st_room_wait="Жду начала трансляции. Не закрывайте это окно.",
    st_room_rec="Идёт запись трансляции...  записано: {t} (часы:минуты:секунды)",
    st_room_rec_vod="Сохраняю запись вебинара с самого начала...  сохранено: {t} из {total} (часы:минуты:секунды). Это уже законченная запись, поэтому она сохраняется быстрее, чем идёт вебинар. Не закрывайте это окно.",
    st_room_rec_late="Идёт запись...  записано: {t} (часы:минуты:секунды). Эфир уже шёл, когда запись началась, поэтому начала вебинара в записи не будет. Если это эфир VK, программа после конца попробует скачать полную запись.",
    st_room_wait_full="Эфир закончился. Жду полную запись от VK, чтобы в видео был весь вебинар. Прошло: {w}, осталось не больше {r}. Можно заниматься другими делами; ноутбук в розетке, крышка и это окно открыты. «Остановить и сохранить» оставит записанное.",
    st_room_getting_full="Полная запись от VK найдена. Скачиваю её. Скачано: {t} (часы:минуты:секунды). "
                         "Начало вебинара в ней есть. Не закрывайте окно.",
    st_room_checking="Проверяю скачанную полную запись... Для длинного видео это может занять несколько "
                     "минут. Не закрывайте окно.",
    st_room_stopping="Останавливаю — сохраняю записанное...",
    st_room_converting="Делаю MP4... Для длинной записи это может занять несколько минут. "
                       "Не закрывайте окно.",
    st_room_cancel="Остановлено. Ничего не записано.",
    st_room_nothing="Из этой комнаты ничего не удалось записать. Возможно, трансляция ещё не "
                    "началась. Попробуйте ещё раз, когда вебинар идёт.",
    st_room_done="Готово! Запись ({t}) сохранена в MP4 в вашей папке загрузок.",
    st_room_done_late="Готово, но запись неполная: нет начала вебинара, потому что эфир уже шёл, когда запись началась. Запись ({t}) сохранена в MP4 в вашей папке загрузок.",
    st_room_done_late_nofull="Готово, но запись неполная: нет начала вебинара, и VK не опубликовал полную запись. Запись ({t}) сохранена в MP4. Полное видео можно позже скачать с VK: попросите помощника найти его адрес.",
    st_room_done_kept="Готово! Запись ({t}) сохранена в MP4 в вашей папке загрузок. Исходная "
                      "копия (.ts) тоже оставлена; удалите её, когда убедитесь, что MP4 "
                      "воспроизводится.",
    st_room_done_skipped="Готово, но запись неполная: не загрузились некоторые фрагменты (их число: {n}), в видео могут быть скачки. Если школа хранит запись, запишите ещё раз. MP4 и копия (.ts) в папке загрузок.",
    st_room_done_check="Готово, но длина видео ({t}) не совпадает с загруженным. Проверьте, "
                       "что MP4 воспроизводится до конца. Исходная копия (.ts) тоже оставлена.",
    st_room_done_stalled="Готово, но запись, возможно, неполная: трансляция не передавала видео {m} мин., поэтому запись закончена на этом месте. Файл MP4 ({t}) лежит в папке загрузок. Исходная копия (.ts) тоже оставлена.",
    dl_close_title="Идёт загрузка",
    dl_close_ask="Программа ещё работает (скачивает или делает видео). Если закрыть её сейчас, работа остановится, и видео не будет закончено. Всё равно закрыть?",
    room_close_title="Идёт запись",
    room_stop_wait_ask="Программа ждёт полную запись от VK. Если остановить её сейчас, в видео не будет начала вебинара. Всё равно остановить?",
    room_close_ask="Идёт запись. Если закрыть программу сейчас, запись остановится, и файл MP4 "
                   "не будет создан (полная запись от VK тоже не скачается). Исходная копия (.ts) останется в папке загрузок; позже её можно "
                   "превратить в видео кнопкой «Сделать MP4». Всё равно закрыть?",
    room_err_link="Эта ссылка не похожа на вебинар. В адресе должно быть /room/ (вебинарная комната) или /pl/webinar/show (страница вебинара школы), либо это должно быть видео или эфир VK. Скопируйте адрес страницы, где показывают вебинар.",
    room_err_gc_page="Страницу вебинара не удалось открыть. Сначала войдите на сайт школы («Вход на сайты») и повторите. Если у школы нет пароля, нажмите на этой странице кнопку «Школа просит ваше имя?».",
    room_err_gc_nostream="Нет адреса трансляции: школа, вероятно, не впустила программу. Если страница просит имя и почту, нажмите «Школа просит ваше имя?», потом «Начать запись». Есть пароль — «Вход на сайты».",
    room_err_gc_socket="Нет связи с каналом вебинара школы, поэтому запись НЕ идёт. Проверьте интернет и снова нажмите «Начать запись». Если время вебинара ещё не прошло, повторяйте и позовите помощника. (После конца вебинара школа его видео уже не показывает.)",
    room_err_gc_info="Школа не выдала список видео этого вебинара. Подождите минуту и попробуйте ещё раз. Если не получится, сообщите тому, кто вам помогает.",
    enter_btn="Школа просит ваше имя?  Войти в комнату здесь...",
    enter_btn_site="Нет пароля, только имя?  Войти здесь...",
    enter_title="Вход по имени",
    enter_help="Для страницы, которая просит имя (иногда и электронную почту), без пароля. Отправляется только этой школе; программа это не хранит.",
    enter_site="Адрес страницы (тот, который вы вставляете):",
    enter_name="Ваше имя (как в форме школы):",
    enter_phone="Ваш телефон (только если форма его просит; иначе оставьте пустым):",
    enter_email="Электронная почта (если страница просит только имя, оставьте пустой):",
    enter_err_email="Эта страница просит и электронную почту. Напишите ту, с которой вы регистрировались, и снова нажмите «Войти».",
    enter_consent="Согласие: отправить школе моё имя, почту и телефон (то, что указано) и отметить за меня галочки согласия (условия школы, личные данные).",
    enter_go="Войти",
    enter_busy="Выполняется вход — это может занять до минуты. Подождите...",
    enter_err_empty="Заполните адрес (он начинается с https://) и имя (и верную почту, если пишете её) и поставьте галочку.",
    enter_room_in_link="Ваши данные вставлены в ссылку комнаты. Нажмите «Начать запись».",
    enter_not_needed="Этой странице вход не нужен, поэтому ничего не отправлено. В «Записать вебинар» нажмите «Начать запись».",
    d_webinar="Это вебинар или прямой эфир. Откройте «Записать вебинар» и нажмите «Начать запись» (прямой эфир — до его начала).",
    scan_webinar="Это страница вебинара, а не список видео. Откройте «Записать вебинар» и вставьте ссылку там.",
    enter_err_form="На этой странице нет формы входа. Если в браузере вы уже внутри, используйте файл входа («Вход на сайты»: дополнение, вход на сайт, «Export»).",
    enter_err_fail="Школа не пустила программу. Проверьте имя и адрес и попробуйте ещё раз. Если снова не выйдет, добавьте файл входа или позовите помощника.",
    enter_err_registered="Школа приняла форму, но вход не выполнен. Возможно, она прислала письмо. Нажмите «Отмена», откройте «Вход на сайты»: пароль или файл входа.",
    enter_ok="Вход на {host} выполнен. Дальше: для видео откройте «Скачать видео»; для вебинара — «Записать вебинар» и нажмите «Начать запись».",
    room_err_signin="Комната не пустила программу. Откройте ссылку в браузере и проверьте, "
                    "что она ещё работает. Если нет — попросите у школы новую ссылку.",
    room_err_closed="Комната всё ещё показывает форму входа. Возможно, ссылка устарела или "
                    "скопирована не полностью — скопируйте весь адрес снова или попросите у "
                    "школы новую ссылку.",
    room_err_setup="Комната не отвечает. Проверьте интернет и попробуйте ещё раз.",
    room_err_channel="Не удалось подключиться к трансляции комнаты. Подождите минуту и снова "
                     "нажмите «Начать запись».",
    room_err_type="Эта комната показывает видео из источника, который программа пока не умеет "
                  "записывать. Сообщите тому, кто вам помогает, и назовите ему этот код: {vt}",
    room_err_vk_link="VK не открыл это видео. Проверьте ссылку. Для закрытого эфира нужен файл входа: страница «Вход на сайты».",
    room_err_vk="Комната показывает видео из VK, но программа не смогла получить от VK адрес видео. "
                "Возможно, видео ещё недоступно, или VK просит пройти проверку. Подождите пять минут "
                "и снова нажмите «Начать запись». Если снова не получится, сообщите тому, кто вам "
                "помогает.",
    room_err_enc="Эта трансляция зашифрована (защищена от копирования). Программа не может её записать и не пытается обойти защиту. Смотрите её на сайте.",
    room_err_audio="В этой трансляции звук передаётся отдельно от картинки, и такой прямой эфир программа записать не может. Если школа позже опубликует запись, снова нажмите «Начать запись» или позовите помощника.",
    room_err_sound="Не удалось полностью загрузить звук этого вебинара, поэтому видео не сохранено. Проверьте интернет и снова нажмите «Начать запись».",
    st_room_rec_sound="Сначала сохраняю звук записанного вебинара, потом картинку. Не закрывайте это окно.",
    room_stop_ask="Остановить запись сейчас? Уже сохранённое останется, остальной части вебинара в видео не будет.",
    room_stop_ask_sound="Остановить сейчас? Видео ещё не сохранено: скачанное пропадёт, и придётся начать заново. Всё равно остановить?",
    room_stop_ask_full="Остановить сейчас? Скачанная часть полной записи пропадёт; останется только ваша прежняя запись эфира. Всё равно остановить?",
    st_room_done_cut="Готово, но запись неполная: сохранение остановилось до конца ({t} из {total}). Чтобы получить всё видео, снова нажмите «Начать запись». MP4 и копия (.ts) в папке загрузок.",
    st_room_done_stopped="Готово. Вы остановили запись, поэтому того, что было дальше, в видео нет. MP4 ({t}) в папке загрузок.",
    d_disk="На диске нет места. Освободите место или выберите папку на другом диске (страница «Скачать видео», кнопка «Изменить») и повторите.",
    st_room_net_wait="Сервер видео не отвечает (пропал интернет?). Программа ждёт до 30 минут и продолжит сама. Не закрывайте это окно.",
    st_room_silent="Уже минуту с сайта не приходит новое видео. Программа продолжает его искать. Проверьте в браузере, идёт ли вебинар. Не закрывайте это окно.",
    st_room_rec_earlier="Идёт запись...  сохранено: {t} (часы:минуты:секунды). Вебинар уже начался: то, что было раньше ({e}), осталось на сервере и тоже сохраняется.",
    st_room_done_earlier="Готово! Запись ({t}) сохранена как MP4 в папке загрузок. То, что было до нажатия «Начать запись», взято с сервера: проверьте, что начало на месте.",
    st_room_done_short="Готово, но почти ничего не записалось: с сайта пришло только {t} видео. Проверьте вебинар в браузере и запишите ещё раз. MP4 и копия (.ts) в папке загрузок.",
    st_room_done_noaudio="Готово, но БЕЗ ЗВУКА, поэтому эта запись неудачная. Файл .ts в папке загрузок оставлен. Покажите это сообщение помощнику.",
    st_room_done_late_gaps="Готово, но запись неполная: нет начала вебинара (эфир уже шёл), а дальше могут быть пропуски или запись оборвалась раньше. Запись ({t}) лежит в папке загрузок; исходная копия (.ts) тоже оставлена.",
    st_done_part="Сохранены не все видео: {ok} из {n}. Попробуйте ещё раз или позовите помощника (раздел «Для помощника»).",
    room_err_stream="Комната дала ссылку на видео, которую программа не смогла открыть. "
                    "Сообщите тому, кто вам помогает, что ссылка на видео не открылась.",
    room_err_disk="Не удалось записать файл. Возможно, на диске нет места. Освободите место "
                  "(около 1 ГБ на каждый час вебинара) и снова нажмите «Начать запись».",
    room_err_disk_part="На диске нет места или в папку нельзя записать. Всё записанное до этого "
                       "лежит в файле «{name}» в папке загрузок. Освободите место и "
                       "воспользуйтесь кнопкой «Сделать MP4» для этого файла.",
    room_err_unexpected="В программе произошла ошибка. Откройте «Для помощника» и сообщите "
                        "тому, кто вам помогает.",
    st_done="Готово! Видео сохранено.", st_done_n="Готово! Сохранено видео: {ok} из {n}.",
    st_done_n_audio="Готово! Сохранено файлов со звуком: {ok} из {n}.",
    st_none_saved="Не удалось скачать ни одного видео.",
    left_lt_min="Осталось меньше минуты", left_min="Осталось примерно: {n} {unit}",
    no_link="Сначала скопируйте адрес видео в браузере, потом нажмите "
            "«Вставить ссылку».",
    not_link="Скопированный текст — не адрес страницы. Скопируйте адрес из строки "
             "вверху браузера.",
    busy="Подождите — видео уже скачивается.",
    wait_lang="Подождите, пока закончится скачивание.",
    st_updating="Обновляю программу скачивания... Это может занять минуту.",
    st_updated="Обновлено. Закройте программу, откройте её снова и попробуйте ещё раз.",
    st_update_failed="Обновить не удалось. Проверьте подключение к интернету.",
    st_installing="Устанавливаю модуль (FFmpeg)... Это может занять несколько минут.",
    st_helper_ready="Модуль (FFmpeg) установлен.",
    st_helper_failed="Не удалось установить модуль (FFmpeg). Обратитесь к помощнику.",
    act_update="Обновить", act_install="Установить модуль",
    d_youtube="YouTube не отдал видео. YouTube часто меняется — обычно помогает "
              "обновление программы.",
    d_browser="Браузер не даёт доступ к входу на сайты. Один раз настройте "
              "«Вход на сайты».",
    d_bot="YouTube просит подтвердить, что вы не робот. Войдите в YouTube и настройте "
          "«Вход на сайты».",
    d_not_yet="Сайт пока не отдаёт видео. Если это прямой эфир, он, возможно, ещё не начался: "
              "попробуйте позже.",
    d_cert="Проблема с защищённым соединением. Попросите помощника открыть "
           "«Для помощника».",
    d_ffmpeg="Не хватает модуля (FFmpeg). Нажмите «Установить модуль».",
    d_ffmpeg_audio="Чтобы сделать файл MP3, нужен модуль (FFmpeg). Он не установлен, ничего не скачано. Нажмите «Установить модуль», потом снова «Скачать звук».",
    page_video_only="Эта страница всегда сохраняет видео, не звук.",
    d_private="Это закрытое видео — сайту нужно знать, что вы вошли. Настройте "
              "«Вход на сайты».",
    d_not_video="По этому адресу нет видео, или этот сайт не поддерживается.",
    d_no_player="На этой странице не найдено видео. Обычно оно видно только после входа: откройте «Вход на сайты». Просят только имя? Там есть кнопка «Нет пароля, только имя?». Иначе сайт может не поддерживаться.",
    d_drm="Это видео защищено от копирования (DRM), как фильмы на Netflix. С вашим входом всё в порядке — эта программа не может его сохранить и не пытается обойти защиту. Смотрите его на сайте или в приложении сайта.",
    d_network="Нет интернета, или сайт не отвечает. Попробуйте через минуту.",
    d_other="Что-то пошло не так. Помощник увидит подробности в разделе "
            "«Для помощника».",
    scan_title="Несколько видео на странице",
    scan_help="Для урока курса или любой страницы с несколькими видео. Скопируйте адрес "
              "страницы, нажмите «Вставить ссылку», затем «Найти видео».",
    find="Найти видео", looking="Ищу...",
    open_list="Открыть список...", list_pick="Выберите файл .txt или .json со ссылками на видео",
    list_loaded="Загружено ссылок из файла: {n}. Снимите отметку с ненужных и нажмите "
                "синюю кнопку.",
    list_empty="В этом файле не найдено ни одного адреса.",
    scan_list_hdr="Найденные видео — щёлкните по строке, чтобы отметить или снять отметку",
    tick_all="Отметить все", untick_all="Снять все",
    dl_ticked="Скачать отмеченные", downloading_n="Скачиваю видео: {n}...",
    scan_none="Видео не найдены. Если на странице нужен вход, настройте "
              "«Вход на сайты» и попробуйте снова.",
    scan_front="Это главная страница сайта. Откройте нужный урок или канал и "
               "скопируйте его адрес.",
    scan_found="Найдено видео: {n}. Снимите отметку с ненужных и нажмите «Скачать отмеченные». Они будут сохранены в папку: {folder}.",
    scan_reading="Читаю урок {i} из {n}...",
    room_low_disk="На диске, куда сохраняются видео, свободно только {gb} ГБ. Этого хватит примерно на {h} ч вебинара (запись, а потом MP4). Если вебинар длиннее, нажмите «Нет» и освободите место. Всё равно записывать?",
    no_page="Сначала скопируйте адрес страницы и нажмите «Вставить ссылку».",
    nothing_ticked="Сначала отметьте хотя бы одно видео (щёлкните по строке).",
    ck_title="Вход на сайты",
    ck_help="Нужно только для закрытых видео, платных курсов и видео с ограничением "
            "по возрасту. Делается один раз и работает месяцами. Программа сама "
            "найдёт сохранённый файл.",
    ck_step1="Установите бесплатное дополнение для браузера", ck_btn1="Открыть дополнение",
    ck_step2="Войдите на сайты, которыми пользуетесь", ck_btn2="Открыть сайты",
    ck_step3="Нажмите значок дополнения, затем «Export»", ck_btn3="Готово, сохранено",
    ck_files="Файлы входа на этом компьютере",
    ck_browse="Выбрать файл...", ck_rescan="Искать снова", ck_forget="Не использовать",
    ck_forget_q="Перестать использовать файл входа?\n\nСам файл останется на компьютере.",
    ck_list_none="   Пока нет — открытые видео скачиваются и без него.",
    ck_sites="сайтов: {n}", ck_imported="Найден файл входа: {name}",
    ck_bad_file="Этот файл — не файл входа (cookies.txt).",
    ck_pick="Выберите файл cookies.txt",
    login_btn="Войти по паролю",
    login_help="Только для сайтов с курсами на платформе GetCourse, которой пользуются многие онлайн-школы (в адресе есть /teach/). Введите электронную почту или логин и пароль, которые вы используете на этом сайте. Они отправляются только на этот сайт. Пароль программа не сохраняет, но хранит на этом компьютере файл входа (удалить его можно кнопкой «Выйти (удалить сохранённые входы)»). Не работает, если сайт просит проверку «Я не робот» (CAPTCHA) или код из сообщения на телефон — тогда используйте шаги с файлом входа на странице «Вход на сайты».",
    login_title="Вход на сайт с курсом",
    login_site="Адрес страницы урока (начинается с https://). Он взят из поля со ссылкой — проверьте, что он верный:",
    login_email="Электронная почта или логин:", login_pass="Пароль:",
    login_show="Показать пароль", login_go="Войти", login_cancel="Отмена",
    login_busy="Выполняется вход - это может занять до минуты. Подождите...",
    login_ok="Вход на {host} выполнен. Для одного видео нажмите синюю кнопку «Скачать видео». Для всего курса откройте «Несколько видео».",
    login_ok_unchecked="Вход на {host} выполнен, но страницу урока не удалось открыть для проверки. Попробуйте: одно видео — синяя кнопка «Скачать видео»; весь курс — «Несколько видео на странице».",
    login_err_empty="Заполните адрес (он начинается с https://), электронную почту или логин и пароль.",
    login_err_https="Адрес должен начинаться с https:// — пароль никогда не отправляется по незащищённому соединению.",
    login_err_address="Этот адрес выглядит неправильно (в нём есть знак @ или пробел). Скопируйте его заново из адресной строки браузера.",
    login_err_site="Это не похоже на сайт GetCourse. Используйте шаги с файлом входа на "
                   "странице «Вход на сайты» (шаги с «Открыть дополнение»).",
    login_err_bad="Сайт не принял электронную почту (логин) или пароль.",
    login_err_captcha="Сайт просит проверку (CAPTCHA), которую программа не может пройти. "
                       "Используйте шаги с файлом входа на странице «Вход на сайты» "
                       "(шаги с «Открыть дополнение»).",
    login_err_verify="Пароль принят, но страница урока всё равно просит войти. Проверьте, "
                     "что этот урок открыт для вашего аккаунта на сайте.",
    login_err_net="Не удалось связаться с сайтом. Проверьте интернет и повторите.",
    login_err_disk="Вход выполнен, но файл входа не удалось сохранить на этом компьютере "
                   "(нет места на диске или папка закрыта для записи).",
    login_err_other="Войти не получилось. Попробуйте ещё раз. Если снова не получится, "
                    "попросите помощника открыть раздел «Для помощника».",
    act_login="Войти",
    logout_btn="Выйти (удалить сохранённые входы)",
    logout_q="Удалить сохранённые входы для этих сайтов?\n\n{hosts}\n\nЧтобы скачивать их "
             "закрытые уроки, нужно будет войти снова.",
    logout_none="Из этого окна сохранённых входов нет.",
    logout_done="Выход выполнен: сохранённые входы удалены.",
    clip_paste="Вставить", clip_copy="Копировать", clip_cut="Вырезать", login_site_said="Сайт ответил:",
    sites_title="Откройте сайт и войдите", sites_open="Открыть {name}", close="Закрыть",
    dt_title="Для помощника",
    dt_copy_log="Скопировать журнал",
    dt_copied="Журнал скопирован. Вставьте его в сообщение (Ctrl и V) и отправьте тому, кто вам помогает.",
    dt_ssl="Проверка сертификатов:", ssl_auto="Автоматически (сертификаты Windows)",
    ssl_strict="Строго (certifi)", ssl_skip="Без проверки (крайняя мера)",
    dt_yt="YouTube: сначала без входа (помогает при «page needs to be reloaded»)",
    dt_update="Обновить программу скачивания", dt_ffmpeg="Установить модуль (FFmpeg)",
    dt_log="Журнал", dt_clear_log="Очистить журнал",
    sys_ssl="Защищённые соединения", sys_ffmpeg="Модуль (FFmpeg)",
    sys_cookies="Файл входа", sys_engine="Программа скачивания",
    sys_version="Версия программы",
    sys_ok="работает", sys_missing="нет", sys_none="нет",
),
}

def default_lang() -> str:
    """The saved choice; otherwise Russian when Windows is Russian, else English."""
    s = load_settings().get("lang")
    if s in T:
        return s
    if sys.platform == "win32":
        try:
            import ctypes
            if ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0x3FF == 0x19:
                return "ru"
        except Exception:
            pass
    return "en"

def ru_plural(n, one, few, many):
    n = abs(n) % 100
    if 11 <= n <= 14:
        return many
    n %= 10
    return one if n == 1 else few if 2 <= n <= 4 else many

# ══════════════════════════════════════════════════════════════
#  6.  CHECK-LISTBOX
# ══════════════════════════════════════════════════════════════
class CheckListbox(tk.Frame):
    """Click a row to tick / untick. Works on an outside list so the items
    survive a rebuild of the window (language switch)."""
    def __init__(self, parent, items, **kw):
        super().__init__(parent, bg=C["panel"], highlightthickness=1,
                         highlightbackground=C["border"], **kw)
        self._items = items
        self._lb = tk.Listbox(self, font=(UI, 13), bg=C["panel"], fg=C["text"],
                              selectmode=tk.BROWSE, selectbackground="#C7E0F4",
                              selectforeground=C["text"], activestyle="none",
                              relief=tk.FLAT, bd=0, height=4)
        self._lb.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=8, pady=6)
        self._lb.bind("<Button-1>", self._toggle)
        for k in ("<space>", "<Return>"):                    # Up / Down move, Space / Enter ticks
            self._lb.bind(k, self._toggle_key)
        sb = ttk.Scrollbar(self, command=self._lb.yview)
        sb.pack(side=tk.RIGHT, fill=tk.Y, pady=4)
        self._lb["yscrollcommand"] = sb.set
        for i in range(len(self._items)):
            self._lb.insert(tk.END, ""); self._redraw(i)

    def _row(self, it):
        return f"  {'☑' if it['checked'] else '☐'}   {it['title'][:80]}    ({it['site']})"

    def _redraw(self, i):
        self._lb.delete(i); self._lb.insert(i, self._row(self._items[i]))
        self._lb.itemconfig(i, fg=C["text"] if self._items[i]["checked"] else C["muted"])

    def _toggle(self, e):
        i = self._lb.nearest(e.y)
        if 0 <= i < len(self._items):
            self._items[i]["checked"] ^= True; self._redraw(i)

    def _toggle_key(self, e=None):
        sel = self._lb.curselection()
        i = sel[0] if sel else 0
        if 0 <= i < len(self._items):
            self._items[i]["checked"] ^= True; self._redraw(i)
            self._lb.selection_clear(0, tk.END); self._lb.selection_set(i); self._lb.activate(i)
        return "break"

    def add(self, url, site, title, checked=True, **extra):
        self._items.append(dict(url=url, site=site, title=title, checked=checked, **extra))
        self._lb.insert(tk.END, ""); self._redraw(len(self._items) - 1)

    def select_all(self, v=True):
        for i, it in enumerate(self._items): it["checked"] = v; self._redraw(i)

    def selected(self): return [i for i in self._items if i["checked"]]
    def clear(self): self._items.clear(); self._lb.delete(0, tk.END)

# ══════════════════════════════════════════════════════════════
#  7.  APPLICATION
#  One simple main screen for the user; everything else is a page reached
#  from the menu on the left. Big text, light colours, one blue button.
# ══════════════════════════════════════════════════════════════
_awake = threading.local()                  # the Linux sleep blocker of each worker thread


def _linux_awake(on):
    """systemd-inhibit holds the block while `cat` runs; `cat` ends when its pipe closes, also if the program dies."""
    try:
        if on and shutil.which("systemd-inhibit"):
            _awake.proc = subprocess.Popen(["systemd-inhibit", "--what=sleep:idle", "--who=Video Downloader",
                                            "--why=Downloading or recording", "cat"],
                                           stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                           stderr=subprocess.DEVNULL)
        elif not on and getattr(_awake, "proc", None):
            proc, _awake.proc = _awake.proc, None
            proc.stdin.close()
            proc.wait(timeout=5)
    except Exception:
        pass


def stays_awake(method):
    """The computer must not go to sleep while this worker thread runs."""
    @functools.wraps(method)
    def run(self, *args, **kw):
        self._keep_awake(True)
        try:
            return method(self, *args, **kw)
        finally:
            self._keep_awake(False)
    run.stays_awake = True
    return run


class App(tk.Tk):

    def __init__(self):
        if sys.platform == "win32":
            try:
                import ctypes
                # Own taskbar identity, so Windows shows the logo instead of Python's icon
                ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                    "MY.VideoDownloader")
                # Sharp text on scaled screens (125 % / 150 %) instead of blurry
                # bitmap stretching. Window sizes are scaled by hand below.
                ctypes.windll.shcore.SetProcessDpiAwareness(1)
            except Exception:
                pass
        super().__init__()
        self._lang = default_lang()

        s = self.winfo_fpixels("1i") / 96.0          # 1.0 at 100 %, 1.5 at 150 %
        self._sc = s
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        # 840 high: the Russian "Record a webinar room" page needs about 780 px at this width (measured 2026-11-20)
        w, h = min(int(1120 * s), sw - 40), min(int(840 * s), sh - 90)
        self.geometry(f"{w}x{h}+{max(0, (sw - w) // 2)}+{max(0, (sh - h) // 3)}")
        self.minsize(min(int(1000 * s), sw - 40), min(int(840 * s), sh - 90))
        self.configure(bg=C["bg"])

        # Window / taskbar icon: the program's own picture (the panda stays inside the window)
        self._icon_imgs = [i for i in map(_logo_image, (APP_ICON_B64, APP_ICON_SMALL_B64)) if i is not None]
        if self._icon_imgs:
            try:
                self.iconphoto(True, *self._icon_imgs)
            except Exception:
                pass

        self._dl_dir = remembered_dir()
        self._cookies_file = ""; self._auto_cookie = ""; self._cookie_files = []
        self._running = self._scanning = self._url_checking = False
        self._url_check_id = None
        self._ffmpeg = _find_ffmpeg()
        self._page_url = ""
        self._watch_seen = set(); self._watching = True
        self._engine_ver = ""
        self._lookup_cache = {}             # short-lived page / player lookups (_cached)
        self._last_conv = ""                # last file made by "Convert to MP4"
        self._open_dir = ""                 # the course folder of the last list download ("Open folder")
        self._page = "main"
        self._batch = None                  # (i, n) while downloading ticked videos
        self._last_clip = ""                # last link taken from the clipboard
        self._last_hook = 0.0

        # State kept outside the widgets, so a language switch rebuilds the
        # window without losing anything
        self._url_var = tk.StringVar(); self._page_var = tk.StringVar()
        self._mode_var = tk.StringVar(value="video")    # "video" | "audio" (main screen only)
        self._audio_run = False             # the mode the running download started with
        self._room_var = tk.StringVar()
        self._room_active = False           # a webinar room is being waited for / recorded
        self._room_stop = threading.Event()
        self._room_shown = 0.0              # when the recording time was last shown
        self._done_note = None              # final message of a room recording (see _conv_done)
        self._late_start = False            # the room was already on air when the recording was started
        self._room_busy = False             # the room worker is alive (waiting, recording, fetching, checking, converting)
        self._waiting_full = False          # waiting for VK to publish the full recording
        self._fetching_full = False         # VK's full recording is being downloaded
        self._wait_nofull = False           # waited for VK's full recording and it never came
        self._room_idle_min = 3             # minutes without a new piece after which a recording ends
        self._yt_nocookie = tk.BooleanVar(value=True)
        self._prog = tk.DoubleVar()
        self._ssl_mode = "auto"
        self._log_lines = []
        self._scan_items = []
        self._status_state = ("idle", "st_ready", None, {})
        self._url_state = None
        self._scan_state = ("", {})
        self._url_var.trace_add("write", self._url_changed)

        self._build()
        for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            self.bind_all(seq, self._wheel, add="+")
        self.bind_all("<FocusIn>", self._see, add="+")
        self.after(250,  self._watch_body)
        self.after(300,  self._rescan_cookies)
        self.after(700,  self._startup_report)
        self.after(900,  self._auto_paste)
        self.after(1200, self._bg_update)
        self.after(1800, self._refresh_ffmpeg)
        self.bind("<Activate>", self._on_activate)
        threading.Thread(target=self._cookie_watcher, daemon=True).start()
        self.protocol("WM_DELETE_WINDOW", self._close)

    def _close(self):
        if self._room_active or self._done_note or self._room_busy:     # a webinar room is being recorded / made into MP4
            if not messagebox.askyesno(self.t("room_close_title"), self.t("room_close_ask"),
                                       icon="warning", default="no", parent=self):
                return
            self._room_stop.set()
        elif self._running or self._scanning:                          # an ordinary download / scan / conversion
            if not messagebox.askyesno(self.t("dl_close_title"), self.t("dl_close_ask"),
                                       icon="warning", default="no", parent=self):
                return
        self._closing = True                                           # a conversion must not start its second pass
        p = getattr(self, "_conv_proc", None)                          # a running MP4 conversion would go on without a window
        if p is not None and p.poll() is None:
            try:
                p.kill()
                p.wait(timeout=5)                         # Windows holds the file until the process is gone
            except (OSError, subprocess.TimeoutExpired):
                pass
            try:
                os.remove(getattr(self, "_conv_tmp", "") or "")
            except OSError:
                pass
        self._watching = False; self.destroy()

    def t(self, key, **kw):
        s = T[self._lang].get(key) or T["en"][key]
        s = s.format(**kw) if kw else s
        if self._lang == "en":
            s = re.sub(r"\b1 (video|website|link)s\b", r"1 \1", s)          # "1 videos" -> "1 video"
        elif self._lang == "ru":
            s = re.sub(r"«[^»]*»", lambda m: m.group(0).replace(" ", "\u00a0"), s)   # «Вход на сайты» stays on one line
        return s

    # ══════════════════════════════════════════════════════════
    #  LAYOUT
    #  row0 header · row1 pages (grows) · row2 STATUS PANEL (always
    #  visible, never clipped) · row3 links to the other pages
    # ══════════════════════════════════════════════════════════

    def _build(self):
        self.title(self.t("app_title"))
        self.grid_rowconfigure(2, weight=1)
        self.grid_columnconfigure(0, weight=1)
        self._style()

        self._header().grid(row=0, column=0, sticky="ew")
        tk.Frame(self, height=1, bg=C["border"]).grid(row=1, column=0, sticky="ew")
        mid = tk.Frame(self, bg=C["bg"])
        mid.grid(row=2, column=0, sticky="nsew")
        mid.grid_columnconfigure(1, weight=1); mid.grid_rowconfigure(0, weight=1)
        self._nav(mid).grid(row=0, column=0, sticky="ns")
        content = tk.Frame(mid, bg=C["bg"])
        content.grid(row=0, column=1, sticky="nsew")
        content.grid_rowconfigure(0, weight=1); content.grid_columnconfigure(0, weight=1)
        # The pages live on a canvas, so that a low screen (a 1366x768 laptop) can scroll to their bottom
        self._view = tk.Frame(content, bg=C["bg"])
        self._view.grid(row=0, column=0, sticky="nsew", padx=24, pady=(16, 8))
        self._view.grid_rowconfigure(0, weight=1); self._view.grid_columnconfigure(0, weight=1)
        self._canvas = tk.Canvas(self._view, bg=C["bg"], highlightthickness=0, bd=0, width=1, height=1,
                                 yscrollincrement=20)
        self._canvas.grid(row=0, column=0, sticky="nsew")
        self._vsb = ttk.Scrollbar(self._view, orient="vertical", command=self._canvas.yview)
        self._canvas.configure(yscrollcommand=self._vsb.set)
        self._body = tk.Frame(self._canvas, bg=C["bg"])
        self._body_win = self._canvas.create_window(0, 0, window=self._body, anchor="nw")
        self._body_size = None
        self._canvas.bind("<Configure>", lambda _: self._fit_body())
        self._body.grid_rowconfigure(0, weight=1); self._body.grid_columnconfigure(0, weight=1)
        self._pages = {"main": self._page_main(), "scan": self._page_scan(),
                       "room": self._page_room(),
                       "cookies": self._page_cookies(), "details": self._page_details()}
        for f in self._pages.values():
            f.grid(row=0, column=0, sticky="nsew")
        self._statuspanel(content).grid(row=1, column=0, sticky="ew", padx=24, pady=(0, 16))

        # Re-show everything that was on screen before a rebuild
        for text, tag in self._log_lines:
            self._log_insert(text, tag)
        kind, key, action, kw = self._status_state
        self._set_status(kind, key, action, **kw)
        self._render_url_info(); self._render_scan_info()
        self._refresh_cookie_list()
        self._startup_report(quiet=True)
        self._show(self._page)

    def _style(self):
        st = ttk.Style(); st.theme_use("clam")
        st.configure("Big.Horizontal.TProgressbar", troughcolor=C["panel2"],
                     background=C["blue"], darkcolor=C["blue"], lightcolor=C["blue"],
                     bordercolor=C["border"], thickness=8)
        st.configure("D.TCombobox", fieldbackground=C["panel"], background=C["panel2"],
                     foreground=C["text"], arrowcolor=C["text"])
        self.option_add("*TCombobox*Listbox.font", (UI, 12))

    def _label(self, parent, text="", size=13, bold=False, fg=None, bg=None, wrap=False,
               **kw):
        l = tk.Label(parent, text=text, font=(UI, size, "bold") if bold else (UI, size),
                     fg=fg or C["text"], bg=bg or C["bg"], anchor=tk.W, justify=tk.LEFT,
                     **kw)
        if wrap:        # wrap to whatever width the layout gives the label
            l.bind("<Configure>", lambda e: l.config(wraplength=max(100, e.width - 4)))
        return l

    def _header(self):
        h = tk.Frame(self, bg=C["header"])
        # Logo, upper left. Kept as an attribute or Tk garbage-collects it
        # and the label renders blank.
        self._logo_img = _logo_image(LOGO_HEADER_B64)
        if self._logo_img is not None:
            # The logo artwork is white on transparent (made for a dark background): it sits on its own black tile,
            # as the original logo is drawn; the artwork itself is not changed, only placed.
            tk.Label(h, image=self._logo_img, bg="#000000", bd=0, padx=6, pady=4
                     ).pack(side=tk.LEFT, padx=(20, 14), pady=8)
        tk.Label(h, text=self.t("app_title"), font=(UI, 18, "bold"), fg=C["text"],
                 bg=C["header"]).pack(side=tk.LEFT, padx=(0 if self._logo_img else 20, 0),
                                       pady=12)
        _btn(h, self.t("lang_switch"), self._switch_lang, bg=C["panel2"], fg=C["text"],
             font=(UI, 12)).pack(side=tk.RIGHT, padx=(8, 20), ipadx=12, ipady=4)
        self._pill = tk.Label(h, text="", font=(UI, 13, "bold"), bg=C["pill_ok_bg"],
                              fg=C["pill_ok"], cursor="hand2", padx=14, pady=5)
        self._pill.pack(side=tk.RIGHT, padx=10)
        self._pill.bind("<Button-1>", lambda _: self._show("details"))
        self._pill.config(takefocus=1, highlightthickness=2, highlightbackground=C["header"], highlightcolor=C["blue"])
        for k in ("<Return>", "<space>"):
            self._pill.bind(k, lambda _: self._show("details"))
        self._pill.lower()                         # Tab order follows the picture: the pill comes before the language button
        return h

    # The five pages, in the left menu: (page, text key, icon glyph of Segoe Fluent Icons / Segoe MDL2 Assets)
    NAV_PAGES = (("main", "nav_i_main", "\uE896"), ("scan", "nav_i_scan", "\uE8A9"), ("room", "nav_i_room", "\uE714"),
                 ("cookies", "nav_i_cookies", "\uE774"), ("details", "nav_i_details", "\uE897"))

    def _nav(self, parent):
        """The left menu: icon + name per page, the open page is marked by a bar, a white row and bold blue text
        (not by colour alone). Tab reaches every row, Enter / Space opens it."""
        import tkinter.font as tkfont
        fams = set(tkfont.families(self))
        icon_font = next((f for f in ("Segoe Fluent Icons", "Segoe MDL2 Assets") if f in fams), "")
        nav = tk.Frame(parent, bg=C["nav"], width=int(236 * self._sc))
        nav.pack_propagate(False)
        self._nav_rows = {}
        for n, (page, key, glyph) in enumerate(self.NAV_PAGES):
            row = tk.Frame(nav, bg=C["nav"], cursor="hand2", takefocus=1, highlightthickness=2,
                           highlightbackground=C["nav"], highlightcolor=C["blue"])
            row.pack(fill=tk.X, padx=10, pady=(14 if n == 0 else 2, 2))
            bar = tk.Frame(row, width=4, bg=C["nav"])
            bar.pack(side=tk.LEFT, fill=tk.Y, padx=(0, 8), pady=8)
            ic = None
            if icon_font:
                ic = tk.Label(row, text=glyph, font=(icon_font, 16), bg=C["nav"], fg=C["text"], width=2)
                ic.pack(side=tk.LEFT)
            tx = tk.Label(row, text=self.t(key), font=(UI, 13), anchor=tk.W, justify=tk.LEFT,
                          wraplength=int(150 * self._sc), bg=C["nav"], fg=C["text"])
            tx.pack(side=tk.LEFT, fill=tk.X, expand=True, pady=10)
            self._nav_rows[page] = (row, bar, ic, tx)
            for w in (row, bar, ic, tx):
                if w is None:
                    continue
                w.bind("<Button-1>", lambda _, pg=page: self._show(pg))
                w.bind("<Enter>", lambda _, pg=page: self._nav_paint(pg, True))
                w.bind("<Leave>", lambda _, pg=page: self._nav_paint(pg, False))
            for k in ("<Return>", "<space>"):
                row.bind(k, lambda _, pg=page: self._show(pg))
        return nav

    def _nav_paint(self, page, hover=False):
        row, bar, ic, tx = self._nav_rows[page]
        sel = page == self._page
        bg = C["panel"] if sel else ("#D6E2F0" if hover else C["nav"])
        row.config(bg=bg, highlightbackground=bg)
        bar.config(bg=C["blue"] if sel else bg)
        if ic is not None:
            ic.config(bg=bg, fg=C["blue"] if sel else C["text"])
        tx.config(bg=bg, fg=C["blue"] if sel else C["text"], font=(UI, 13, "bold") if sel else (UI, 13))

    def _nav_refresh(self):
        for pg in self._nav_rows:
            self._nav_paint(pg)

    READY_KEYS = {"main": "st_ready", "scan": "st_ready_scan", "room": "st_ready_room",
                  "cookies": "st_ready_cookies", "details": "st_ready_details"}

    def _idle_key(self):
        """The calm message of the open page (each page says what to do there)."""
        return self.READY_KEYS.get(getattr(self, "_page", "main"), "st_ready")

    def _show(self, name):
        self._page = name
        for pg, f in self._pages.items():
            if pg != name:
                f.grid_remove()                    # a page that is only covered still takes Tab focus
        self._pages[name].grid()
        self._pages[name].tkraise()
        self._nav_refresh()
        self._canvas.yview_moveto(0)
        self.after_idle(self._fit_body)
        try:
            self.title(self.t("app_title") + " - " + self.t(dict((a, b) for a, b, _ in self.NAV_PAGES)[name]))
        except Exception:
            pass
        kind, key, action, kw = self._status_state
        if kind == "idle" and key in self.READY_KEYS.values() and key != self._idle_key():
            self._set_status("idle", self._idle_key())

    # ── SCROLLING OF THE PAGE AREA (only when the screen is too low) ─────────

    def _fit_body(self):
        """Give the open page all the space, or its own height with a scrollbar when that is more."""
        page = getattr(self, "_pages", {}).get(getattr(self, "_page", ""))
        if page is None:
            return
        vw, vh = self._canvas.winfo_width(), self._canvas.winfo_height()
        if vh <= 1:
            return
        need = page.winfo_reqheight()
        if (vw, vh, need) == self._body_size:
            return
        self._body_size = (vw, vh, need)
        self._canvas.itemconfigure(self._body_win, width=vw, height=max(vh, need))
        self._canvas.configure(scrollregion=(0, 0, vw, max(vh, need)))
        if need > vh:
            self._vsb.grid(row=0, column=1, sticky="ns")
        else:
            self._vsb.grid_remove()
            self._canvas.yview_moveto(0)

    def _watch_body(self):
        """A text that grew does not tell the canvas, so look a few times a second."""
        try:
            self._fit_body()
        except tk.TclError:
            pass                                   # the window is being rebuilt or closed
        self.after(250, self._watch_body)

    def _in_pages(self, widget):
        return not isinstance(widget, str) and str(widget).startswith(str(self._body) + ".")

    def _wheel(self, e):
        w = e.widget
        if not self._in_pages(w) and w is not self._canvas:
            return
        if not self._vsb.winfo_ismapped() or w.winfo_class() in ("Listbox", "Text", "TCombobox"):
            return                                 # lists and the log scroll themselves
        up = e.num == 4 or getattr(e, "delta", 0) > 0              # X11 sends buttons 4 / 5
        self._canvas.yview_scroll(-3 if up else 3, "units")

    def _see(self, e):
        """Tab moved to a control below or above the visible part: bring it into view."""
        w = e.widget
        if not self._in_pages(w) or not self._vsb.winfo_ismapped():
            return
        y = w.winfo_rooty() - self._body.winfo_rooty()
        top, vh, total = self._canvas.canvasy(0), self._canvas.winfo_height(), self._body.winfo_height()
        if y < top or y + w.winfo_height() > top + vh:
            self._canvas.yview_moveto(max(0, y + w.winfo_height() - vh + 8) / max(1, total))

    def _page_top(self, parent, title_key):
        """The page title (the left menu replaces the old "Back" button)."""
        f = tk.Frame(parent, bg=C["bg"])
        self._label(f, self.t(title_key), 22, True).pack(side=tk.LEFT)
        return f

    def _entry(self, parent, var, on_return):
        cf = _cardf(parent)
        e = tk.Entry(cf, textvariable=var, font=(UI, 13), bg=C["panel"], fg=C["text"],
                     insertbackground=C["text"], relief=tk.FLAT, bd=0)
        e.pack(fill=tk.BOTH, expand=True, ipady=10, ipadx=10)
        e.bind("<FocusIn>",  lambda _: cf.config(highlightbackground=C["blue"]))
        e.bind("<FocusOut>", lambda _: cf.config(highlightbackground=C["border"]))
        e.bind("<Return>",   lambda _: on_return())
        self._entry_clip(e)             # Ctrl+V also with the Russian keyboard layout
        return cf

    def _dir_name(self):
        """'Downloads' for the usual folder, the full path otherwise."""
        d = os.path.normpath(self._dl_dir)
        if d == os.path.normpath(os.path.join(HOME, "Downloads")):
            return self.t("downloads_folder")
        return d

    # ── MAIN PAGE ──────────────────────────────────────────────────────────

    def _dl_text(self):
        return self.t("download_audio" if self._mode_var.get() == "audio" else "download")

    def _mode_changed(self):
        if not self._running:
            self._dl_btn.config(text="⬇   " + self._dl_text())
            if self._status_state[1] == "st_link_ok":       # keep the hint naming the right button
                self._set_status("idle", "st_link_ok", btn=self._dl_text())

    def _page_main(self):
        outer = tk.Frame(self._body, bg=C["bg"]); outer.grid_columnconfigure(0, weight=1)
        self._page_top(outer, "nav_i_main").grid(row=0, column=0, sticky="ew", pady=(0, 10))
        p = tk.Frame(outer, bg=C["bg"]); p.grid(row=1, column=0, sticky="nsew"); p.grid_columnconfigure(0, weight=1)

        self._label(p, self.t("step1"), 15, True, wrap=True).grid(row=0, column=0,
                                                                   sticky="ew")
        row = tk.Frame(p, bg=C["bg"]); row.grid(row=1, column=0, sticky="ew", pady=(8, 0))
        row.grid_columnconfigure(1, weight=1)
        _btn(row, self.t("paste"), self._paste, bg=C["blue"], font=(UI, 16, "bold")
             ).grid(row=0, column=0, sticky="ns", ipadx=18, ipady=10)
        self._entry(row, self._url_var, self._start_download
                    ).grid(row=0, column=1, sticky="nsew", padx=(10, 0))
        _btn(row, self.t("clear"), self._clear_url, bg=C["panel2"], fg=C["text"],
             font=(UI, 12)).grid(row=0, column=2, sticky="ns", padx=(8, 0), ipadx=10)

        self._url_lbl = self._label(p, "", 14, True, wrap=True)
        self._url_lbl.grid(row=2, column=0, sticky="ew", pady=(8, 0))

        md = tk.Frame(p, bg=C["bg"]); md.grid(row=3, column=0, sticky="w", pady=(10, 4))
        self._label(md, self.t("step2"), 15, True).pack(side=tk.LEFT, padx=(0, 18))
        self._mode_radios = []
        for val, key in (("video", "mode_video"), ("audio", "mode_audio")):
            rb = tk.Radiobutton(md, text=self.t(key), variable=self._mode_var, value=val,
                           command=self._mode_changed, font=(UI, 14), bg=C["bg"],
                           fg=C["text"], activebackground=C["bg"], selectcolor=C["panel"],
                           anchor="w")
            rb.pack(side=tk.LEFT, padx=(0, 24)); self._mode_radios.append(rb)
        self._dl_btn = _btn(p, "⬇   " + self._dl_text(), self._start_download,
                            bg=C["blue"], font=(UI, 22, "bold"))
        self._dl_btn.grid(row=4, column=0, sticky="ew", ipady=12)

        fr = tk.Frame(p, bg=C["bg"]); fr.grid(row=5, column=0, sticky="ew", pady=(12, 0))
        fr.grid_columnconfigure(1, weight=1)
        self._label(fr, self.t("saved_in"), 13, fg=C["muted"]).grid(row=0, column=0, sticky="w")
        self._dir_lbl = self._label(fr, self._dir_name(), 13, True)
        self._dir_lbl.grid(row=0, column=1, sticky="ew", padx=8)
        _btn(fr, self.t("open_folder"), lambda: self._open_folder(self._dl_dir),
             bg=C["panel2"], fg=C["text"], font=(UI, 12)
             ).grid(row=0, column=2, padx=(0, 6), ipadx=10, ipady=4)
        _btn(fr, self.t("change"), self._browse_dir, bg=C["panel2"], fg=C["text"],
             font=(UI, 12)).grid(row=0, column=3, ipadx=10, ipady=4)

        cv = tk.Frame(p, bg=C["bg"]); cv.grid(row=6, column=0, sticky="ew", pady=(10, 0))
        cv.grid_columnconfigure(0, weight=1)
        self._label(cv, self.t("conv_hint"), 13, fg=C["muted"], wrap=True
                    ).grid(row=0, column=0, sticky="ew")
        self._conv_btn = _btn(cv, self.t("convert"), self._convert_mp4, bg=C["panel2"],
                              fg=C["text"], font=(UI, 12))
        self._conv_btn.grid(row=0, column=1, padx=(8, 0), ipadx=10, ipady=4)
        return outer

    # ── WEBINAR ROOM PAGE ──────────────────────────────────────────────────

    def _page_room(self):
        p = tk.Frame(self._body, bg=C["bg"]); p.grid_columnconfigure(0, weight=1)
        self._page_top(p, "room_title").grid(row=0, column=0, sticky="ew", pady=(0, 6))
        self._label(p, self.t("room_help"), 13, fg=C["muted"], wrap=True
                    ).grid(row=1, column=0, sticky="ew")
        row = tk.Frame(p, bg=C["bg"]); row.grid(row=2, column=0, sticky="ew", pady=(12, 0))
        row.grid_columnconfigure(1, weight=1)
        _btn(row, self.t("paste"), lambda: self._paste_into(self._room_var), bg=C["blue"],
             font=(UI, 14, "bold")).grid(row=0, column=0, sticky="ns", ipadx=12)
        self._entry(row, self._room_var, self._start_room
                    ).grid(row=0, column=1, sticky="nsew", padx=(10, 0))
        self._label(p, self.t("page_video_only"), 13, fg=C["muted"], wrap=True
                    ).grid(row=6, column=0, sticky="ew", pady=(14, 0))
        self._room_btn = _btn(p, "●   " + self.t("room_start"), self._start_room,
                              bg=C["blue"], font=(UI, 20, "bold"))
        self._room_btn.grid(row=3, column=0, sticky="ew", pady=(12, 0), ipady=6)
        self._room_stop_btn = _btn(p, "■   " + self.t("room_stop"), self._stop_room,
                                   bg=C["disabled"], font=(UI, 16, "bold"))
        self._room_stop_btn.config(state=tk.DISABLED)
        self._room_stop_btn.grid(row=4, column=0, sticky="ew", pady=(8, 0), ipady=3)
        _btn(p, self.t("enter_btn"), self._open_enter_room, bg=C["panel2"], fg=C["text"],
             font=(UI, 12)).grid(row=5, column=0, sticky="w", pady=(14, 0), ipadx=12, ipady=4)
        return p

    def _room_buttons(self, busy):
        """Start only when idle; Stop only while waiting for / recording a room."""
        stop_on = busy and self._room_active
        _recolor(self._room_btn, C["disabled"] if busy else C["blue"])
        self._room_btn.config(state=tk.DISABLED if busy else tk.NORMAL)
        _recolor(self._room_stop_btn, C["red"] if stop_on else C["disabled"])
        self._room_stop_btn.config(state=tk.NORMAL if stop_on else tk.DISABLED)

    # ── SCAN PAGE ──────────────────────────────────────────────────────────

    def _page_scan(self):
        p = tk.Frame(self._body, bg=C["bg"])
        p.grid_columnconfigure(0, weight=1); p.grid_rowconfigure(6, weight=1)
        self._page_top(p, "scan_title").grid(row=0, column=0, sticky="ew", pady=(0, 6))
        self._label(p, self.t("page_video_only"), 12, fg=C["muted"], wrap=True
                    ).grid(row=1, column=0, sticky="ew")
        self._label(p, self.t("scan_help"), 13, fg=C["muted"], wrap=True
                    ).grid(row=2, column=0, sticky="ew")

        row = tk.Frame(p, bg=C["bg"]); row.grid(row=3, column=0, sticky="ew", pady=(10, 0))
        row.grid_columnconfigure(1, weight=1)
        _btn(row, self.t("paste"), lambda: self._paste_into(self._page_var), bg=C["blue"],
             font=(UI, 14, "bold")).grid(row=0, column=0, sticky="ns", ipadx=12)
        self._entry(row, self._page_var, self._start_scan
                    ).grid(row=0, column=1, sticky="nsew", padx=(10, 0))
        self._scan_btn = _btn(row, self.t("find"), self._start_scan, bg=C["blue"],
                              font=(UI, 14, "bold"))
        self._scan_btn.grid(row=0, column=2, sticky="ns", padx=(10, 0), ipadx=12)

        self._scan_lbl = self._label(p, "", 13, True, wrap=True)
        self._scan_lbl.grid(row=4, column=0, sticky="ew", pady=(8, 4))

        hdr = tk.Frame(p, bg=C["bg"]); hdr.grid(row=5, column=0, sticky="ew", pady=(0, 4))
        hdr.grid_columnconfigure(0, weight=1)     # the hint wraps; the buttons never move
        self._label(hdr, self.t("scan_list_hdr"), 12, fg=C["muted"], wrap=True
                    ).grid(row=0, column=0, sticky="ew")
        _btn(hdr, self.t("open_list"), self._open_list, bg=C["panel2"], fg=C["text"], font=(UI, 11)
             ).grid(row=0, column=1, padx=(8, 12), ipadx=8, ipady=2)
        _btn(hdr, self.t("tick_all"), lambda: self._scan_list.select_all(True),
             bg=C["panel2"], fg=C["text"], font=(UI, 11)
             ).grid(row=0, column=2, padx=(0, 6), ipadx=8, ipady=2)
        _btn(hdr, self.t("untick_all"), lambda: self._scan_list.select_all(False),
             bg=C["panel2"], fg=C["text"], font=(UI, 11)
             ).grid(row=0, column=3, ipadx=8, ipady=2)
        self._scan_list = CheckListbox(p, self._scan_items)
        self._scan_list.grid(row=6, column=0, sticky="nsew")
        p.grid_rowconfigure(6, weight=1, minsize=80)   # at least two rows visible

        self._dl_sel_btn = _btn(p, "⬇   " + self.t("dl_ticked"), self._download_selected,
                                bg=C["blue"], font=(UI, 18, "bold"))
        self._dl_sel_btn.grid(row=7, column=0, sticky="ew", pady=(10, 0), ipady=10)
        return p

    # ── COOKIES PAGE ───────────────────────────────────────────────────────

    def _page_cookies(self):
        p = tk.Frame(self._body, bg=C["bg"])
        p.grid_columnconfigure(0, weight=1); p.grid_rowconfigure(6, weight=1)
        self._page_top(p, "ck_title").grid(row=0, column=0, sticky="ew", pady=(0, 6))
        lb = tk.Frame(p, bg=C["bg"]); lb.grid(row=1, column=0, sticky="ew", pady=(0, 4))
        lb.grid_columnconfigure(0, weight=1)
        _btn(lb, self.t("login_btn"), self._open_login, bg=C["blue"], font=(UI, 13, "bold")
             ).grid(row=0, column=0, sticky="ew", ipady=3)
        _btn(lb, self.t("logout_btn"), self._logout, bg=C["panel2"], fg=C["text"],
             font=(UI, 11)).grid(row=0, column=1, sticky="ew", padx=(8, 0), ipady=4, ipadx=8)
        self._label(p, self.t("ck_help"), 13, fg=C["muted"], wrap=True
                    ).grid(row=2, column=0, sticky="ew")
        _btn(p, self.t("enter_btn_site"), self._open_enter_room, bg=C["panel2"], fg=C["text"],
             font=(UI, 12)).grid(row=4, column=0, sticky="w", pady=(8, 0), ipadx=12, ipady=4)

        wiz = tk.Frame(p, bg=C["panel"], padx=16, pady=10, highlightthickness=1,
                       highlightbackground=C["border"])
        wiz.grid(row=3, column=0, sticky="ew", pady=(10, 0))
        wiz.grid_columnconfigure(1, weight=1)
        for i, (desc, btxt, cmd, col) in enumerate([
                ("ck_step1", "ck_btn1", self._open_extension, C["blue"]),
                ("ck_step2", "ck_btn2", self._open_sites, C["blue"]),
                ("ck_step3", "ck_btn3", self._rescan_cookies, C["blue"])]):
            self._label(wiz, f"{i + 1}.", 15, True, bg=C["panel"]
                        ).grid(row=i, column=0, sticky="w", pady=3)
            self._label(wiz, self.t(desc), 13, bg=C["panel"], wrap=True
                        ).grid(row=i, column=1, sticky="ew", padx=10)
            _btn(wiz, self.t(btxt), cmd, bg=col, font=(UI, 12, "bold")
                 ).grid(row=i, column=2, sticky="ew", pady=3, ipadx=10, ipady=3)

        bar = tk.Frame(p, bg=C["bg"]); bar.grid(row=5, column=0, sticky="ew", pady=(10, 4))
        self._label(bar, self.t("ck_files"), 13, True).pack(side=tk.LEFT)
        for key, cmd in (("ck_forget", self._clear_cookies), ("ck_rescan", self._rescan_cookies),
                         ("ck_browse", self._browse_cookies)):
            _btn(bar, self.t(key), cmd, bg=C["panel2"], fg=C["text"], font=(UI, 11)
                 ).pack(side=tk.RIGHT, padx=(6, 0), ipadx=8, ipady=2)

        card = _cardf(p); card.grid(row=6, column=0, sticky="nsew")
        sb = ttk.Scrollbar(card); sb.pack(side=tk.RIGHT, fill=tk.Y, pady=4)
        self._cookie_list = tk.Listbox(card, font=(UI, 12), bg=C["panel"], fg=C["text"],
                                       selectbackground="#C7E0F4",
                                       selectforeground=C["text"], activestyle="none",
                                       relief=tk.FLAT, bd=0, height=3, yscrollcommand=sb.set)
        self._cookie_list.pack(fill=tk.BOTH, expand=True, padx=8, pady=6)
        sb.config(command=self._cookie_list.yview)
        self._cookie_list.bind("<<ListboxSelect>>", self._pick_cookie)
        p.grid_rowconfigure(6, weight=1, minsize=64)   # the list never shrinks to nothing
        return p

    # ── DETAILS PAGE (for the helper) ──────────────────────────────────────

    def _page_details(self):
        p = tk.Frame(self._body, bg=C["bg"])
        p.grid_columnconfigure(0, weight=1); p.grid_rowconfigure(6, weight=1)
        self._page_top(p, "dt_title").grid(row=0, column=0, sticky="ew", pady=(0, 8))
        self._sys_lbl = tk.Label(p, text="", font=(MONO, 11), fg=C["text"], bg=C["bg"],
                                 anchor=tk.W, justify=tk.LEFT)
        self._sys_lbl.grid(row=2, column=0, sticky="ew")

        opt = tk.Frame(p, bg=C["bg"]); opt.grid(row=3, column=0, sticky="ew", pady=(10, 0))
        self._label(opt, self.t("dt_ssl"), 12, True).grid(row=0, column=0, sticky="w")
        modes = ["auto", "strict", "skip"]
        cb = ttk.Combobox(opt, values=[self.t("ssl_" + m) for m in modes], state="readonly",
                          width=34, font=(UI, 12), style="D.TCombobox")
        cb.current(modes.index(self._ssl_mode))
        cb.bind("<<ComboboxSelected>>",
                lambda _: setattr(self, "_ssl_mode", modes[cb.current()]))
        cb.grid(row=0, column=1, sticky="w", padx=8)
        tk.Checkbutton(opt, text=self.t("dt_yt"), variable=self._yt_nocookie, font=(UI, 12),
                       bg=C["bg"], fg=C["text"], selectcolor=C["panel"],
                       activebackground=C["bg"], activeforeground=C["text"],
                       relief=tk.FLAT, bd=0, highlightthickness=0
                       ).grid(row=1, column=0, columnspan=2, sticky="w", pady=(6, 0))

        btns = tk.Frame(p, bg=C["bg"]); btns.grid(row=4, column=0, sticky="ew", pady=(10, 0))
        _btn(btns, self.t("dt_update"), self._force_update, bg=C["panel2"], fg=C["text"],
             font=(UI, 12)).pack(side=tk.LEFT, ipadx=10, ipady=4)
        self._ffmpeg_btn = _btn(btns, self.t("dt_ffmpeg"), self._install_ffmpeg,
                                bg=C["panel2"], fg=C["text"], font=(UI, 12))

        top = tk.Frame(p, bg=C["bg"]); top.grid(row=5, column=0, sticky="ew", pady=(14, 4))
        self._label(top, self.t("dt_log"), 13, True).pack(side=tk.LEFT)
        _btn(top, self.t("dt_clear_log"), self._clear_log, bg=C["panel2"], fg=C["text"],
             font=(UI, 11)).pack(side=tk.RIGHT, ipadx=8)
        _btn(top, self.t("dt_copy_log"), self._copy_log, bg=C["blue"],
             font=(UI, 11, "bold")).pack(side=tk.RIGHT, padx=(0, 8), ipadx=8)
        card = _cardf(p); card.grid(row=6, column=0, sticky="nsew")
        card.grid_rowconfigure(0, weight=1); card.grid_columnconfigure(0, weight=1)
        self._log_box = tk.Text(card, font=(MONO, 10), bg=C["panel"], fg=C["text"],
                                insertbackground=C["text"], relief=tk.FLAT, bd=0, height=6,
                                wrap=tk.WORD, state=tk.DISABLED, padx=10, pady=6)
        self._log_box.grid(row=0, column=0, sticky="nsew")
        vsb = ttk.Scrollbar(card, orient="vertical", command=self._log_box.yview)
        vsb.grid(row=0, column=1, sticky="ns", pady=4)
        self._log_box["yscrollcommand"] = vsb.set
        for tg, fg in [("ok", C["green_text"]), ("err", C["red"]), ("info", C["blue"]),
                       ("warn", C["orange"]), ("plain", C["muted"])]:
            self._log_box.tag_config(tg, foreground=fg)
        return p

    # ── STATUS PANEL (outside the pages — never clipped) ───────────────────

    STATUS_FG = {"idle": "text", "busy": "blue", "ok": "green_text", "warn": "orange",
                 "err": "red"}
    STATUS_BG = {"idle": ("#E9EFF7", "#7D8999"), "busy": ("#E3EFFB", "#0F6CBD"), "ok": ("#DFF6DD", "#0B5E0B"),
                 "warn": ("#FFF4CE", "#8A5A00"), "err": ("#FDE7E9", "#A4262C")}

    def _statuspanel(self, parent=None):
        w = tk.Frame(parent or self, bg=C["panel"], padx=16, pady=8, highlightthickness=1,
                     highlightbackground=C["border"])
        self._st_panel = w
        w.grid_columnconfigure(0, weight=1)
        self._st_main = self._label(w, "", 16, True, bg=C["panel"], wrap=True)
        self._st_main.config(height=2, anchor=tk.NW)      # two lines high; a longer message shrinks its type and grows (_fit_status)
        self._st_main.grid(row=0, column=0, sticky="ew")
        self._st_main.bind("<Configure>", lambda e: self._fit_status(), add="+")
        self._st_sub = self._label(w, "", 13, fg=C["muted"], bg=C["panel"])
        self._st_sub.grid(row=1, column=0, sticky="ew", pady=(2, 0))
        self._st_btn = _btn(w, "", None, bg=C["blue"], font=(UI, 13, "bold"))
        self._st_btn.grid(row=0, column=1, rowspan=2, sticky="e", padx=(12, 0),
                          ipadx=12, ipady=6)
        self._st_btn.grid_remove()
        ttk.Progressbar(w, variable=self._prog, maximum=100,
                        style="Big.Horizontal.TProgressbar"
                        ).grid(row=2, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        return w

    def _actions(self):
        return {"folder":  (self.t("open_folder"), lambda: self._open_folder(self._open_dir or self._dl_dir)),
                "cookies": (self.t("nav_cookies"), lambda: self._show("cookies")),
                "room":    (self.t("nav_i_room"), self._to_room),
                "login":   (self.t("act_login"), self._open_login),
                "update":  (self.t("act_update"), self._force_update),
                "ffmpeg":  (self.t("act_install"), self._install_ffmpeg),
                "details": (self.t("nav_details"), lambda: self._show("details")),
                "convfolder": (self.t("open_folder"), lambda: self._open_folder(
                    os.path.dirname(self._last_conv) if self._last_conv else self._dl_dir))}

    def _to_room(self):
        """The "Record a webinar" button under a webinar link: that page, with the link already in its box."""
        link = self._url_var.get().strip()
        if (is_gc_webinar_link(link) or vk_link_page(link)) and not self._running:
            self._room_var.set(link)
        self._show("room")
        if not self._running:
            self._set_status("idle", self._idle_key())

    def _set_status(self, kind, key, action=None, sub="", **kw):
        """The one place the user reads what is happening. Stored as keys, so it
        can be shown again in the other language."""
        self._status_state = (kind, key, action, kw)
        icon = {"ok": "✓  ", "warn": "⚠  ", "err": "✗  "}.get(kind, "")
        bgc, edge = self.STATUS_BG[kind]
        self._st_panel.config(bg=bgc, highlightbackground=edge)
        self._st_main.config(text=icon + self.t(key, **kw), fg=C[self.STATUS_FG[kind]], bg=bgc)
        self._fit_status()
        self._st_sub.config(text=sub, bg=bgc)
        if sub: self._st_sub.grid()             # no empty line when there is nothing to say
        else:   self._st_sub.grid_remove()
        if action:
            label, cmd = self._actions()[action]
            self._st_btn.config(text=label, command=cmd)
            self._st_btn.grid()
        else:
            self._st_btn.grid_remove()

    def _fit_status(self):
        """A message must never be cut off: if it needs more than two lines at the normal size, use a smaller size first
        (16 -> 14 -> 13 -> 12 pt) and, only if that is not enough, more lines. Short messages keep the calm two-line panel."""
        lab = self._st_main
        try:
            import tkinter.font as tkfont
            text = lab.cget("text")
            width = max(100, (lab.winfo_width() if lab.winfo_width() > 60 else self.winfo_width() - 520) - 8)
            best = None
            for size, room in ((16, 2), (14, 3), (13, 3), (12, 5)):
                f = tkfont.Font(family=UI, size=size, weight="bold")
                lines = 0
                for para in text.split("\n"):
                    cur = ""
                    n = 1
                    for word in para.split(" "):
                        trial = (cur + " " + word) if cur else word
                        if cur and f.measure(trial) > width:
                            n += 1; cur = word
                        else:
                            cur = trial
                    lines += n
                best = (size, max(2, lines))
                if lines <= room:
                    break
            if (lab.cget("height"), lab.cget("font")) != (best[1], f"{UI} {best[0]} bold"):
                lab.config(font=(UI, best[0], "bold"), height=best[1])
        except Exception:
            pass                                      # a measuring problem must never hide the message

    def _copy_log(self):
        """The system lines and the activity log as one text on the clipboard (the log box itself cannot be selected)."""
        try:
            lines = "\n".join(t for t, _ in self._log_lines)
            text = f"Universal Video Downloader {APP_VER}\n{self._sys_lbl.cget('text')}\n\n{lines}\n"
            self.clipboard_clear()
            self.clipboard_append(text)
            self.update()                                   # the text stays on the clipboard after the window closes
            self._set_status("ok", "dt_copied")
        except Exception as e:
            self._log(f"Could not copy the log: {clean(e)[:100]}", "warn")

    def _time_left(self, eta):
        if eta is None:
            return ""
        if eta < 60:
            return self.t("left_lt_min")
        n = int(round(eta / 60))
        unit = (ru_plural(n, "минута", "минуты", "минут") if self._lang == "ru"
                else "minute" if n == 1 else "minutes")
        return self.t("left_min", n=n, unit=unit)

    # ── LOG (on the Details page) ──────────────────────────────────────────

    def _log(self, msg, tag="plain"):
        text = scrub(clean(msg))                # the one place: nothing personal reaches the log or its copy
        self._log_lines.append((text, tag))
        del self._log_lines[:-2000]
        self._log_insert(text, tag)

    def _log_insert(self, text, tag):
        self._log_box.config(state=tk.NORMAL)
        self._log_box.insert(tk.END, text + "\n", tag)
        self._log_box.see(tk.END); self._log_box.config(state=tk.DISABLED)

    def _clear_log(self):
        self._log_lines.clear()
        self._log_box.config(state=tk.NORMAL); self._log_box.delete("1.0", tk.END)
        self._log_box.config(state=tk.DISABLED)

    # ── LANGUAGE ───────────────────────────────────────────────────────────

    def _switch_lang(self):
        if self._running or self._scanning:
            self._set_status("warn", "wait_lang"); return
        self._lang = "ru" if self._lang == "en" else "en"
        save_settings(lang=self._lang)
        for w in self.winfo_children():
            w.destroy()
        self._build()
        if self._status_state[1] == "st_link_ok":       # the button's name inside the hint is a word too
            self._set_status("idle", "st_link_ok", btn=self._dl_text())

    # ══════════════════════════════════════════════════════════
    #  COOKIES
    # ══════════════════════════════════════════════════════════

    def _cookie_watcher(self):
        dirs = [d for d in COOKIE_DIRS if os.path.isdir(d)]
        for d in dirs:
            for p in glob.glob(os.path.join(d, "*.txt")):
                self._watch_seen.add(os.path.realpath(p))
        while self._watching:
            time.sleep(2)
            try:
                for d in dirs:
                    for p in glob.glob(os.path.join(d, "*.txt")):
                        rp = os.path.realpath(p)
                        if rp in self._watch_seen: continue
                        self._watch_seen.add(rp); time.sleep(0.6)
                        if valid_cookiefile(rp):
                            self.after(0, lambda x=rp: self._auto_import(x))
            except Exception:
                pass

    def _auto_import(self, path):
        self._cookies_file = path
        doms = cookie_domains(path)
        self._log(f"Cookies imported: {os.path.basename(path)} ({len(doms)} sites)", "ok")
        self._rescan_cookies()
        if not self._running:
            self._set_status("ok", "ck_imported", name=os.path.basename(path))

    def _open_extension(self):
        webbrowser.open(CHROME_EXT)
        self._log("Opened the add-on page.", "info")

    def _open_sites(self):
        d = tk.Toplevel(self); d.title(self.t("nav_cookies"))
        d.configure(bg=C["bg"], padx=30, pady=16); d.transient(self); d.grab_set()
        self._label(d, self.t("sites_title"), 15, True).pack(pady=(0, 12))
        for name, url in SITES:
            _btn(d, self.t("sites_open", name=name), lambda u=url: webbrowser.open(u),
                 bg=C["blue"], font=(UI, 13, "bold")).pack(fill=tk.X, pady=4, ipady=8)
        _btn(d, self.t("close"), d.destroy, bg=C["panel2"], fg=C["text"],
             font=(UI, 12)).pack(pady=(14, 0), ipadx=24, ipady=5)

    # ── CLIPBOARD KEYS ─────────────────────────────────────────────────────

    def _entry_clip(self, e):
        """Ctrl+V / C / X / A on ANY keyboard layout (Tk on Windows does not see "V" when
        the Russian layout is active, so Ctrl+V did nothing), plus a right-click menu."""
        secret = lambda: str(e.cget("show")) != ""      # never copy a hidden password out

        def paste(_=None):
            try: txt = e.clipboard_get().replace("\r", "").replace("\n", "")
            except tk.TclError: return "break"
            try:
                if e.selection_present(): e.delete("sel.first", "sel.last")
            except tk.TclError: pass
            e.insert(tk.INSERT, txt); return "break"

        def copy(_=None):
            if not secret():
                try: s = e.selection_get()
                except tk.TclError: return "break"
                e.clipboard_clear(); e.clipboard_append(s)
            return "break"

        def cut(_=None):
            if not secret():
                copy()
                try: e.delete("sel.first", "sel.last")
                except tk.TclError: pass
            return "break"

        def sel_all(_=None):
            e.select_range(0, tk.END); e.icursor(tk.END); return "break"

        keys = {86: paste, 67: copy, 88: cut, 65: sel_all}      # Windows key codes V C X A
        e.bind("<Control-KeyPress>", lambda ev: keys[ev.keycode]() if ev.keycode in keys else None)

        def menu(ev):
            m = tk.Menu(e, tearoff=0, font=(UI, 12))
            m.add_command(label=self.t("clip_paste"), command=paste)
            if not secret():
                m.add_command(label=self.t("clip_copy"), command=copy)
                m.add_command(label=self.t("clip_cut"), command=cut)
            e.focus_set()
            m.tk_popup(ev.x_root, ev.y_root)
        e.bind("<Button-3>", menu)

    # ── LOG IN WITH A PASSWORD (GetCourse schools) ─────────────────────────

    def _open_login(self):
        d = tk.Toplevel(self); d.title(self.t("login_title"))
        d.configure(bg=C["bg"], padx=26, pady=18); d.transient(self); d.grab_set()
        d.resizable(False, False)
        wrap = int(560 * self.winfo_fpixels("1i") / 96)
        v_site, v_mail, v_pass = tk.StringVar(), tk.StringVar(), tk.StringVar()
        busy = [False]
        u = self._url_var.get().strip()
        if u.lower().startswith("https://") and not is_youtube(u) and not is_vk(u):
            v_site.set(u)                   # the link box, unless it is clearly not a course site

        def field(var, secret=False):
            cf = _cardf(d)
            e = tk.Entry(cf, textvariable=var, font=(UI, 13), bg=C["panel"], fg=C["text"],
                         insertbackground=C["text"], relief=tk.FLAT, bd=0, width=52,
                         show="•" if secret else "")
            e.pack(fill=tk.X, ipady=8, ipadx=8)
            e.bind("<FocusIn>",  lambda _: cf.config(highlightbackground=C["blue"]))
            e.bind("<FocusOut>", lambda _: cf.config(highlightbackground=C["border"]))
            e.bind("<Return>",   lambda _: go())
            self._entry_clip(e)
            return cf, e

        self._label(d, self.t("login_title"), 16, True).pack(fill=tk.X)
        tk.Label(d, text=self.t("login_help"), font=(UI, 12), fg=C["muted"], bg=C["bg"],
                 anchor=tk.W, justify=tk.LEFT, wraplength=wrap).pack(fill=tk.X, pady=(4, 10))
        tk.Label(d, text=self.t("login_site"), font=(UI, 12, "bold"), fg=C["text"], bg=C["bg"],
                 anchor=tk.W, justify=tk.LEFT, wraplength=wrap).pack(fill=tk.X)
        cf_site, e_site = field(v_site); cf_site.pack(fill=tk.X, pady=(2, 8))
        self._label(d, self.t("login_email"), 12, True).pack(fill=tk.X)
        cf_mail, e_mail = field(v_mail); cf_mail.pack(fill=tk.X, pady=(2, 8))
        self._label(d, self.t("login_pass"), 12, True).pack(fill=tk.X)
        cf_pass, e_pass = field(v_pass, secret=True); cf_pass.pack(fill=tk.X, pady=(2, 4))
        show = tk.BooleanVar(value=False)
        tk.Checkbutton(d, text=self.t("login_show"), variable=show, font=(UI, 12),
                       command=lambda: e_pass.config(show="" if show.get() else "•"),
                       bg=C["bg"], fg=C["text"], selectcolor=C["panel"],
                       activebackground=C["bg"], activeforeground=C["text"],
                       relief=tk.FLAT, bd=0, highlightthickness=0).pack(anchor=tk.W)
        msg = tk.Label(d, text="", font=(UI, 12, "bold"), bg=C["bg"], fg=C["muted"],
                       anchor=tk.W, justify=tk.LEFT, wraplength=wrap)
        msg.pack(fill=tk.X, pady=(8, 4))
        bar = tk.Frame(d, bg=C["bg"]); bar.pack(fill=tk.X, pady=(6, 0))
        go_btn = _btn(bar, self.t("login_go"), lambda: go(), bg=C["blue"],
                      font=(UI, 14, "bold"))
        go_btn.pack(side=tk.LEFT, ipadx=22, ipady=6)
        cancel_btn = _btn(bar, self.t("login_cancel"), lambda: close(), bg=C["panel2"],
                          fg=C["text"], font=(UI, 12))
        cancel_btn.pack(side=tk.RIGHT, ipadx=14, ipady=4)

        def alive(): return d.winfo_exists()

        def close():
            if not busy[0]:             # a login in progress cannot be cancelled half way
                d.destroy()
        d.protocol("WM_DELETE_WINDOW", close)
        d.bind("<Escape>", lambda _: close())

        def post(fn):                   # from the worker thread; the main window may be gone
            try: self.after(0, fn)
            except Exception: pass

        def go():
            if busy[0]:
                return
            site, mail, pw = v_site.get().strip(), v_mail.get().strip(), v_pass.get()
            if not (self._is_link(site) and mail and pw):
                msg.config(text=self.t("login_err_empty"), fg=C["red"]); return
            busy[0] = True
            msg.config(text=self.t("login_busy"), fg=C["blue"])
            _recolor(go_btn, C["disabled"]); go_btn.config(state=tk.DISABLED)
            cancel_btn.config(state=tk.DISABLED)
            host = host_of(site)
            self._log(f"Logging in to {host} (the password is not logged)", "info")

            def work():
                try:
                    path, checked = school_login(site, mail, pw)
                except LoginError as e:
                    post(lambda e=e: failed(e))
                except Exception as e:
                    post(lambda e=e: failed(LoginError("login_err_other", clean(e)[:120])))
                else:
                    post(lambda: done(path, checked))

            def idle():
                busy[0] = False
                if alive():
                    _recolor(go_btn, C["blue"]); go_btn.config(state=tk.NORMAL)
                    cancel_btn.config(state=tk.NORMAL)

            def failed(e):
                self._log(f"Login to {host} failed: {e.args[0]} {e.info}", "warn")
                idle()
                if alive():
                    extra = (f"\n{self.t('login_site_said')} {e.info}"
                             if e.info and e.args[0] in ("login_err_bad", "login_err_captcha",
                                                         "login_err_other") else "")
                    msg.config(text=self.t(e.args[0]) + extra, fg=C["red"])

            def done(path, checked):
                busy[0] = False
                v_pass.set("")
                self._cookies_file = path       # the login just made is the one in use
                self._lookup_cache.clear()      # a page read before the login showed no players
                self._rescan_cookies()
                self._show("main")
                self._log(f"Logged in to {host}" + ("" if checked else " (lesson page not checked)"),
                          "ok" if checked else "warn")
                self._set_status("ok" if checked else "warn",
                                 "login_ok" if checked else "login_ok_unchecked", host=host)
                if self._url_var.get().strip().startswith("http"):
                    self._url_changed()         # look at the link again, now logged in
                if alive(): d.destroy()

            threading.Thread(target=work, daemon=True).start()

        d.update_idletasks()
        x = self.winfo_rootx() + max(0, (self.winfo_width() - d.winfo_reqwidth()) // 2)
        y = self.winfo_rooty() + max(0, (self.winfo_height() - d.winfo_reqheight()) // 3)
        d.geometry(f"+{x}+{y}")
        (e_mail if v_site.get() else e_site).focus_set()

    def _entry_link(self):
        """The address the name-and-e-mail window starts with: the box of the page the user came from."""
        main, room = self._url_var.get().strip(), self._room_var.get().strip()
        for u in ((room, main) if self._page == "room" else (main, room)):
            if u.lower().startswith("https://"):
                return u
        return ""

    def _open_enter_room(self):
        """'Enter the room' for a school without a password: name + e-mail form (school_enter_room)."""
        d = tk.Toplevel(self); d.title(self.t("enter_title"))
        d.configure(bg=C["bg"], padx=26, pady=18); d.transient(self); d.grab_set()
        d.resizable(False, False)
        wrap = int(560 * self.winfo_fpixels("1i") / 96)
        v_site, v_name, v_mail, v_ok = tk.StringVar(), tk.StringVar(), tk.StringVar(), tk.BooleanVar(value=False)
        v_phone = tk.StringVar()
        busy, refused = [False], [False]
        v_site.set(self._entry_link())

        def field(var):
            cf = _cardf(d)
            e = tk.Entry(cf, textvariable=var, font=(UI, 13), bg=C["panel"], fg=C["text"],
                         insertbackground=C["text"], relief=tk.FLAT, bd=0, width=52)
            e.pack(fill=tk.X, ipady=8, ipadx=8)
            e.bind("<FocusIn>",  lambda _: cf.config(highlightbackground=C["blue"]))
            e.bind("<FocusOut>", lambda _: cf.config(highlightbackground=C["border"]))
            e.bind("<Return>",   lambda _: go())
            self._entry_clip(e)
            return cf, e

        self._label(d, self.t("enter_title"), 16, True).pack(fill=tk.X)
        tk.Label(d, text=self.t("enter_help"), font=(UI, 12), fg=C["muted"], bg=C["bg"],
                 anchor=tk.W, justify=tk.LEFT, wraplength=wrap).pack(fill=tk.X, pady=(4, 10))
        for key, var in (("enter_site", v_site), ("enter_name", v_name), ("enter_email", v_mail), ("enter_phone", v_phone)):
            self._label(d, self.t(key), 12, True).pack(fill=tk.X)
            cf, e = field(var); cf.pack(fill=tk.X, pady=(2, 8))
            if var is v_name: e_name = e
            if var is v_site: e_site = e
        tk.Checkbutton(d, text=self.t("enter_consent"), variable=v_ok, font=(UI, 12), wraplength=wrap,
                       justify=tk.LEFT, bg=C["bg"], fg=C["text"], selectcolor=C["panel"],
                       activebackground=C["bg"], activeforeground=C["text"],
                       relief=tk.FLAT, bd=0, highlightthickness=0).pack(anchor=tk.W)
        msg = tk.Label(d, text="", font=(UI, 12, "bold"), bg=C["bg"], fg=C["muted"],
                       anchor=tk.W, justify=tk.LEFT, wraplength=wrap)
        msg.pack(fill=tk.X, pady=(8, 4))
        bar = tk.Frame(d, bg=C["bg"]); bar.pack(fill=tk.X, pady=(6, 0))
        go_btn = _btn(bar, self.t("enter_go"), lambda: go(), bg=C["blue"], font=(UI, 14, "bold"))
        go_btn.pack(side=tk.LEFT, ipadx=22, ipady=6)
        cancel_btn = _btn(bar, self.t("login_cancel"), lambda: close(), bg=C["panel2"],
                          fg=C["text"], font=(UI, 12))
        cancel_btn.pack(side=tk.RIGHT, ipadx=14, ipady=4)

        def alive(): return d.winfo_exists()

        def close():
            if not busy[0]:
                d.destroy()
        d.protocol("WM_DELETE_WINDOW", close)
        d.bind("<Escape>", lambda _: close())

        def post(fn):
            try: self.after(0, fn)
            except Exception: pass

        def go():
            if busy[0] or refused[0]:                  # refused: another send would only register the visitor again
                return
            site, nm, mail = v_site.get().strip(), v_name.get().strip(), v_mail.get().strip()
            if not (self._is_link(site) and nm and (not mail or "@" in mail) and v_ok.get()):
                msg.config(text=self.t("enter_err_empty"), fg=C["red"]); return
            if not is_gc_webinar_link(site):
                if not mail and re.search(r"/room/[^/]+", urllib.parse.urlsplit(site).path):
                    msg.config(text=self.t("enter_err_email"), fg=C["red"]); return    # a room needs both
                try:                                              # a webinar-room link (/room/): the entry form is the room's own; put name + e-mail into the link
                    self._room_var.set(room_link_with(site, nm, mail, v_phone.get().strip()))
                    self._log("Name and e-mail were added to the room link (they are not logged)", "info")
                    d.destroy()
                    self._show("room")                        # where “Start recording” is
                    self._set_status("ok", "enter_room_in_link")
                    return
                except RoomError:
                    pass
            busy[0] = True
            msg.config(text=self.t("enter_busy"), fg=C["blue"])
            _recolor(go_btn, C["disabled"]); go_btn.config(state=tk.DISABLED)
            cancel_btn.config(state=tk.DISABLED)
            host = host_of(site)
            self._log(f"Entering the room of {host} (name and e-mail are not logged)", "info")

            phone = v_phone.get().strip()                 # read here: Tk values belong to the window's thread

            def work():
                try:
                    path = school_enter_room(site, nm, mail, phone=phone)
                except LoginError as e:
                    post(lambda e=e: failed(e))
                except Exception as e:
                    post(lambda e=e: failed(LoginError("login_err_other", clean(e)[:120])))
                else:
                    post(lambda: done(path))

            def failed(e):
                if e.args[0] == "enter_not_needed" and not self._running:    # nothing was sent: go to where it is recorded
                    busy[0] = False                      # (during another job the window stays and shows the same words)
                    self._log(f"{host}: this webinar page needs no entry; nothing was sent", "info")
                    if alive(): d.destroy()
                    self._room_var.set(site)
                    self._show("room")
                    self._set_status("ok", "enter_not_needed")
                    return
                self._log(f"Entering the room of {host} failed: {e.args[0]} {e.detail or e.info}", "warn")
                busy[0] = False
                if alive():
                    refused[0] = e.args[0] == "enter_err_registered"
                    if not refused[0]:                          # a second press would only register once more
                        _recolor(go_btn, C["blue"]); go_btn.config(state=tk.NORMAL)
                    cancel_btn.config(state=tk.NORMAL)
                    extra = f"\n{self.t('login_site_said')} {e.info}" if e.info and e.args[0] in (
                        "enter_err_fail", "enter_err_registered", "login_err_other") else ""
                    msg.config(text=self.t(e.args[0]) + extra, fg=C["red"])

            def done(path):
                busy[0] = False
                self._cookies_file = path
                self._lookup_cache.clear()
                self._rescan_cookies()
                self._log(f"Entered the room of {host}", "ok")
                self._set_status("ok", "enter_ok", host=host)
                if self._url_var.get().strip().startswith("http") and not is_gc_webinar_link(self._url_var.get()):
                    try:
                        self._url_changed()             # a page that showed no video before the entry: look at it again
                    except Exception:
                        pass
                if alive(): d.destroy()

            threading.Thread(target=work, daemon=True).start()

        d.update_idletasks()
        x = self.winfo_rootx() + max(0, (self.winfo_width() - d.winfo_reqwidth()) // 2)
        y = self.winfo_rooty() + max(0, (self.winfo_height() - d.winfo_reqheight()) // 3)
        y = max(0, min(y, self.winfo_screenheight() - d.winfo_reqheight() - 90))    # the buttons stay on the screen
        d.geometry(f"+{x}+{y}")
        (e_name if v_site.get() else e_site).focus_set()

    def _logout(self):
        """Delete the login files made by the window above (and nothing else)."""
        files = sorted(glob.glob(os.path.join(LOGIN_DIR, "*.txt")))
        if not files:
            messagebox.showinfo(self.t("logout_btn"), self.t("logout_none"), parent=self); return
        hosts = "\n".join(os.path.splitext(os.path.basename(f))[0] for f in files)
        if not messagebox.askyesno(self.t("logout_btn"), self.t("logout_q", hosts=hosts),
                                   icon="warning", default="no", parent=self):
            return
        for f in files:
            try: os.remove(f)
            except OSError as e: self._log(f"Could not delete {os.path.basename(f)}: {clean(e)}", "warn")
            if self._cookies_file and os.path.realpath(self._cookies_file) == os.path.realpath(f):
                self._cookies_file = ""
        self._lookup_cache.clear()
        self._rescan_cookies()
        self._log("Saved logins deleted", "warn")
        self._set_status("ok", "logout_done")

    def _rescan_cookies(self):
        self._cookie_files = discover_cookies()
        self._auto_cookie = self._cookie_files[0][0] if self._cookie_files else ""
        self._refresh_cookie_list()
        self._startup_report(quiet=True)

    def _refresh_cookie_list(self):
        self._cookie_list.delete(0, tk.END)
        if not self._cookie_files:
            self._cookie_list.insert(tk.END, self.t("ck_list_none"))
            self._cookie_list.itemconfig(0, fg=C["muted"]); return
        act = self._cookies_file or self._auto_cookie
        for p, mt, doms in self._cookie_files:
            key = [d for d in doms if any(k in d for k in
                   ("youtube", "vk.", "vimeo", "facebook", "instagram"))]
            self._cookie_list.insert(
                tk.END, f" {'►' if p == act else '  '} {os.path.basename(p)[:28]}   ·   "
                        f"{self.t('ck_sites', n=len(doms))}   ·   "
                        f"{time.strftime('%d.%m.%Y', time.localtime(mt))}   "
                        f"{', '.join(key[:3])}")
            if p == act: self._cookie_list.itemconfig(tk.END, fg=C["green_text"])

    def _pick_cookie(self, _=None):
        s = self._cookie_list.curselection()
        if s and self._cookie_files and s[0] < len(self._cookie_files):
            self._cookies_file = self._cookie_files[s[0]][0]
            self._log(f"Using {os.path.basename(self._cookies_file)}", "info")
            self._rescan_cookies()

    def _clear_cookies(self):
        if not (self._cookies_file or self._auto_cookie):
            return
        if messagebox.askyesno(self.t("ck_forget"), self.t("ck_forget_q"), parent=self):
            self._cookies_file = ""; self._cookie_files = []; self._auto_cookie = ""
            self._refresh_cookie_list()
            self._startup_report(quiet=True)
            self._log("Cookies cleared", "warn")

    def _browse_cookies(self):
        p = filedialog.askopenfilename(parent=self, title=self.t("ck_pick"),
                                       initialdir=os.path.join(HOME, "Downloads"),
                                       filetypes=[("Cookies", "*.txt"), ("All", "*.*")])
        if p:
            if not valid_cookiefile(p):
                messagebox.showwarning(self.t("ck_title"), self.t("ck_bad_file"),
                                       parent=self); return
            self._cookies_file = p
            self._log(f"Cookies loaded: {os.path.basename(p)}", "info")
            self._rescan_cookies()

    # ══════════════════════════════════════════════════════════
    #  OPTIONS + ATTEMPT CHAIN
    # ══════════════════════════════════════════════════════════

    def _skip_ssl(self): return self._ssl_mode == "skip"

    def _ssl_ctx(self):
        if self._skip_ssl():
            c = ssl.create_default_context()
            c.check_hostname = False; c.verify_mode = ssl.CERT_NONE
            return c
        return ssl.create_default_context()

    def _base_opts(self, out_dir=None, referer=None, info_only=False, audio=False):
        o = dict(quiet=True, no_warnings=True, socket_timeout=30,
                 http_headers={"User-Agent": UA})
        if referer: o["http_headers"]["Referer"] = referer
        if self._skip_ssl(): o["nocheckcertificate"] = True
        elif self._ssl_mode == "auto": o["compat_opts"] = {"no-certifi"}
        if info_only: return o
        o["format"]  = FORMAT_MERGE if self._ffmpeg else FORMAT_SINGLE
        o["outtmpl"] = os.path.join(out_dir or self._dl_dir, "%(title).80s.%(ext)s")
        if self._ffmpeg:
            o["ffmpeg_location"] = self._ffmpeg
            o["merge_output_format"] = "mp4"
        if audio and self._ffmpeg:          # sound only: best audio stream -> MP3 (192 kbit/s)
            o["format"] = "bestaudio/best"
            o.pop("merge_output_format", None)
            o["postprocessors"] = [{"key": "FFmpegExtractAudio",
                                    "preferredcodec": "mp3", "preferredquality": "192"}]
        return o

    def _cookie_chain(self, url="") -> list:
        host = host_of(url)
        cands = []
        if self._cookies_file and os.path.isfile(self._cookies_file):
            cands.append(self._cookies_file)
        cands += [p for p, _, _ in self._cookie_files if p not in cands]

        scored = []
        for p in cands:
            doms = cookie_domains(p)
            if is_vk(url):
                # any VK domain counts — we widen the session across them below
                hit = any(d in VK_HOSTS for d in doms)
            else:
                hit = any(host and (host in d or d in host) for d in doms)
            scored.append((0 if hit else 1, p, hit))

        chain = []
        for _, p, hit in sorted(scored, key=lambda x: x[0]):
            use = widen_vk_cookies(p) if is_vk(url) else p
            tag = "✓" if hit else ""
            if use != p:
                tag += " (VK session copied across domains)"
            chain.append((f"cookies[{os.path.basename(p)}]{tag}", {"cookiefile": use}))

        if firefox_available():
            chain.append(("Firefox", {"cookiesfrombrowser": ("firefox", None, None, None)}))
        chain.append(("no cookies", {}))

        # YouTube: cookies make yt-dlp pick the broken tv_downgraded client,
        # so put the cookie-free attempt FIRST for youtube URLs.
        if is_youtube(url) and self._yt_nocookie.get():
            chain = [("no cookies", {})] + [c for c in chain if c[0] != "no cookies"]
        return chain

    SOFT = ("could not copy", "cookie database", "could not find", "unsupported browser",
            "failed to decrypt", "logged-in", "login", "sign in", "private", "403",
            "forbidden", "members only", "not a bot", "confirm you",
            "page needs to be reloaded", "unplayable", "no video formats",
            "requested format is not available", "sabr")

    def _attempt(self, fn, base, url="", note=True):
        """
        Walk (url variant × cookie source × player client) until one works.
        fn is called as fn(opts, url) so a site that answers on several hosts
        (VK) can be retried under each.
        """
        client_sets = YT_CLIENT_SETS if is_youtube(url) else [None]
        variants = url_variants(url) if url else [url]
        last = None
        for u in variants:
            for desc, frag in self._cookie_chain(u):
                for cs in client_sets:
                    o = dict(base); o.update(frag)
                    if cs:
                        o["extractor_args"] = {"youtube": {"player_client": list(cs)}}
                    try:
                        res = fn(o, u)
                        label = desc + (f" + {'/'.join(cs)}" if cs else "")
                        if u != url:
                            label += f"  [via {host_of(u)}]"
                        if note:
                            self.after(0, lambda l=label:
                                       self._log(f"   ✓ worked via {l}", "ok"))
                        return res, label
                    except Exception as e:
                        last = e
                        if any(k in clean(e).lower() for k in self.SOFT):
                            continue
                        if len(variants) > 1:
                            break      # try the next host rather than giving up
                        raise
        raise last if last else RuntimeError("all attempts failed")

    def _diagnose(self, err):
        """Map an error to (message key, 'warn'|'err', action) for the user.
        The raw error goes to the log for the helper."""
        e = clean(err).lower()
        e = e.split("please report this issue")[0]       # yt-dlp's advice says "Confirm you are ...": not the site's words
        if "webinar broadcast page" in e:
            return "d_webinar", "warn", "room"
        if "page needs to be reloaded" in e or "unplayable" in e:
            return "d_youtube", "warn", "update"
        if "could not copy" in e or "cookie database" in e:
            return "d_browser", "warn", "cookies"
        if "not a bot" in e or "confirm you" in e:
            return "d_bot", "warn", "cookies"
        if "certificate" in e:
            return "d_cert", "warn", "details"
        if "ffmpeg is not installed" in e:
            return "d_ffmpeg", "warn", "ffmpeg"
        if "no space left" in e or "errno 28" in e:
            return "d_disk", "err", None
        if "drm protected" in e or "drm-protected" in e or "has drm" in e:
            return "d_drm", "err", None
        if "no video formats found" in e:
            return "d_not_yet", "warn", None
        if any(k in e for k in ("logged-in", "login", "sign in", "private", "403")):
            return "d_private", "warn", "cookies"
        if "no video players" in e:
            return "d_no_player", "warn", "cookies"
        if "unsupported url" in e or "unable to extract" in e:
            return "d_not_video", "err", None
        if any(k in e for k in ("timed out", "getaddrinfo", "urlopen error",
                                "connection refused", "connection reset",
                                "network is unreachable", "failed to resolve")):
            return "d_network", "err", None
        return "d_other", "err", "details"

    # ══════════════════════════════════════════════════════════
    #  DOWNLOAD
    # ══════════════════════════════════════════════════════════

    def _read_clip(self):
        try:
            return self.clipboard_get().strip()
        except tk.TclError:
            return ""

    @staticmethod
    def _is_link(s):
        return bool(re.match(r"https?://\S+$", s or "")) and len(s) < 2000

    def _paste(self):
        clip = self._read_clip()
        if not self._is_link(clip):
            self._set_status("warn", "not_link"); return
        self._last_clip = clip
        self._url_var.set(clip)

    def _paste_into(self, var):
        clip = self._read_clip()
        if not self._is_link(clip):
            self._set_status("warn", "not_link"); return
        var.set(clip)

    def _on_activate(self, e):
        if e.widget is self:
            self.after(200, self._auto_paste)

    def _auto_paste(self):
        """A link copied in the browser is filled in by itself when the user
        comes back to the window. Only web addresses, only new ones, never
        while downloading — and it still waits for the Download button."""
        if self._page != "main" or self._running:
            return
        cur = self._url_var.get().strip()
        if cur and cur != self._last_clip:
            return                      # something typed by hand — leave it alone
        clip = self._read_clip()
        if clip != self._last_clip and self._is_link(clip):
            self._last_clip = clip
            self._url_var.set(clip)
            self._log(f"Link taken from the clipboard: {(referer_for(clip) or clip)[:100]}", "info")

    def _clear_url(self):
        self._last_clip = self._read_clip()     # don't paste the same link straight back
        self._url_var.set(""); self._url_state = None; self._render_url_info()
        if not self._running:
            self._set_status("idle", self._idle_key())

    def _browse_dir(self):
        d = filedialog.askdirectory(initialdir=self._dl_dir, parent=self,
                                    title=self.t("pick_folder"))
        if d:
            self._dl_dir = d
            self._dir_lbl.config(text=self._dir_name())
            save_settings(download_dir=d)          # remembered next launch
            self._log(f"Saving to: {d}", "info")

    def _url_changed(self, *_):
        if self._url_check_id: self.after_cancel(self._url_check_id)
        if self._url_var.get().strip().startswith("http"):
            self._url_state = ("checking",)
            self._url_check_id = self.after(900, self._check_url)
        else:
            self._url_state = None
        self._render_url_info()

    def _render_url_info(self):
        s = self._url_state
        if not s:
            self._url_lbl.config(text="")
        elif s[0] == "checking":
            self._url_lbl.config(text=self.t("checking"), fg=C["muted"])
        elif s[0] == "ok":
            _, title, host, length, n = s
            parts = [host, self.t("n_videos", n=n) if n > 1 else length]
            det = "    ·    ".join(x for x in parts if x)
            self._url_lbl.config(text=self.t("found", title=title) + (("\n" + det) if det else ""), fg=C["green_text"])
        else:
            self._url_lbl.config(text="⚠  " + self.t(s[1]),
                                 fg=C["orange"] if s[2] == "warn" else C["red"])

    def _check_url(self):
        u = self._url_var.get().strip()
        if u and not self._url_checking:
            self._url_checking = True
            threading.Thread(target=self._url_worker, args=(u,), daemon=True).start()

    def _url_worker(self, url):
        def probe(o, u):
            with yt_dlp.YoutubeDL(o) as y: return y.extract_info(u, download=False)
        try:
            meta = {}
            i, _ = self._with_embed(probe, lambda ref: self._base_opts(referer=ref,
                                                                       info_only=True),
                                    url, note=False, meta=meta)
            n = meta["count"]
            title = meta["title"] or i.get("title") or "?"
            # a GetCourse hash, or several videos (part 1's title would mislead):
            # show the page's own name instead
            if n > 1 or re.fullmatch(r"[0-9a-f]{32}", title):
                title = url.split("?")[0].rstrip("/").rsplit("/", 1)[-1] or title
            if vk_link_page(url):
                refuse_live(i)                  # a running broadcast: the way to "Record a webinar" is offered
            host = host_of(url) if n else host_of(i.get("webpage_url") or url)
            length = _dur(i.get("duration", 0)) if n <= 1 else ""
            self.after(0, lambda: self._url_ok(title, host, length, n))
        except Exception as e:
            self.after(0, lambda err=str(e): self._url_fail(err))

    def _url_ok(self, title, host, length="", n=1):
        self._url_checking = False
        self._url_state = ("ok", title, host, length, n); self._render_url_info()     # words are chosen when it is drawn
        if not self._running:
            self._set_status("idle", "st_link_ok", btn=self._dl_text())

    def _url_fail(self, err):
        self._url_checking = False
        key, tag, action = self._diagnose(err)
        self._log(f"Link check failed: {clean(err)[:200]}", "warn")
        if key == "d_not_yet" and vk_link_page(self._url_var.get()):
            action = "room"                             # not begun yet: recording it is what one wants
        self._url_state = ("fail", key, tag); self._render_url_info()
        if not self._running:
            if action == "room":                    # a webinar page: the way there is offered as soon as the link is checked
                self._set_status(tag, key, action=action)
            elif self._status_state[1] == "d_webinar":
                self._set_status("idle", self._idle_key())

    def _hook(self, d):
        """yt-dlp progress — runs in the worker thread, so only post to the GUI."""
        if d["status"] == "downloading":
            now = time.time()
            if now - self._last_hook < 0.25:
                return
            self._last_hook = now
            done = d.get("downloaded_bytes") or 0
            tot = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            pct = min(100, int(done * 100 / tot)) if tot else None
            eta = d.get("eta")
            self.after(0, lambda: self._show_progress(pct, eta))
        elif d["status"] == "finished":
            name = os.path.basename(d.get("filename", ""))
            aud = self._audio_run
            self.after(0, lambda: (self._prog.set(100),
                                   self._set_status("busy", "st_finishing_audio" if aud
                                                    else "st_finishing"),
                                   self._log(f"✔  Downloaded: {name} - now making the MP3 file"
                                             if aud else f"✔  Saved: {name}", "ok")))

    def _show_progress(self, pct, eta):
        if not self._running:
            return
        if pct is not None:
            self._prog.set(pct)
        sub = self._time_left(eta)
        if self._batch:
            i, n = self._batch
            self._set_status("busy", "st_batch", sub=sub, i=i, n=n,
                             pct=pct if pct is not None else "...")
        elif pct is None:
            self._set_status("busy", "st_downloading_nopct", sub=sub)
        else:
            self._set_status("busy", "st_downloading", sub=sub, pct=pct)

    def _set_busy(self, busy, label="downloading"):
        """Grey out both download buttons (and Convert) while anything is running."""
        for b, key in ((self._dl_btn, self._dl_text()), (self._dl_sel_btn, self.t("dl_ticked"))):
            if busy:
                _recolor(b, C["disabled"]); b.config(state=tk.DISABLED)
            else:
                _recolor(b, C["blue"])
                b.config(state=tk.NORMAL, text="⬇   " + key)
        self._conv_btn.config(state=tk.DISABLED if busy else tk.NORMAL)
        for rb in self._mode_radios:                # the mode cannot change during a job
            rb.config(state=tk.DISABLED if busy else tk.NORMAL)
        if busy:
            self._dl_btn.config(text="⏳   " + self.t(label))
        self._room_buttons(busy)

    # ── WEBINAR ROOM: record until the end, then MP4 ───────────────────────

    def _start_room(self):
        link = self._room_var.get().strip()
        if self._running:
            self._set_status("warn", "busy"); return
        if not link:
            self._set_status("warn", "no_link"); return
        try:
            if not is_gc_webinar_link(link) and not vk_link_page(link):
                room_split_link(link)
        except RoomError as e:
            self._set_status("warn", e.key); return
        if not self._ffmpeg:                       # needed for the MP4 at the end
            self._set_status("warn", "d_ffmpeg", action="ffmpeg"); return
        try:
            free = shutil.disk_usage(self._dl_dir).free
        except OSError:
            free = None
        if free is not None and free < 6 * 1024 ** 3:       # 480p: about 1 GB per hour (recording + MP4)
            if not messagebox.askyesno(self.t("nav_room"), self.t("room_low_disk", gb=(f"{free / 1024 ** 3:.1f}").replace(".", "," if self._lang == "ru" else "."),
                                                                       h=max(0, int(free / 1024 ** 3 // 2))),
                                       icon="warning", default="no", parent=self):
                return
        self._running = True; self._room_active = True
        self._room_stop = threading.Event()
        self._set_busy(True, "recording")
        self._prog.set(0); self._set_status("busy", "st_room_signin")
        self._log("─" * 70); self._log("Webinar room: starting", "info")
        threading.Thread(target=self._room_worker, args=(link, self._room_stop),
                         daemon=True).start()

    def _stop_question(self) -> str:
        """What pressing Stop would lose right now ('' = nothing worth asking about)."""
        if getattr(self, "_waiting_full", False):
            return "room_stop_wait_ask"
        if getattr(self, "_saving_sound", False):
            return "room_stop_ask_sound"
        if getattr(self, "_fetching_full", False):
            return "room_stop_ask_full"
        return "room_stop_ask" if getattr(self, "_rec_started", False) else ""

    def _stop_room(self):
        if self._room_active and not self._room_stop.is_set():
            ask = self._stop_question()
            if ask and not messagebox.askyesno(self.t("nav_room"), self.t(ask), icon="warning", default="no", parent=self):
                return
            if not self._room_active or self._room_stop.is_set():      # it ended while the question was open
                return
            if self._stop_question() != ask:                          # something else would be lost now: ask again
                return
            self._room_stop.set()
            self._set_status("busy", "st_room_stopping")

    def _room_end(self, key, kind="warn", **kw):
        self._running = False; self._room_active = False
        self._set_busy(False); self._prog.set(0)
        self._set_status(kind, key, **kw)

    def _room_fail(self, key, **info):
        try:
            text = T["en"][key].format(**info)
        except Exception:
            text = key
        self._log("✘  Webinar room: " + text, "err")
        self._room_end(key, "err", **info)

    def _room_progress(self, secs):
        """The status line changes at most every 3 seconds (a calm screen)."""
        now = time.time()
        if self._room_active and not self._room_stop.is_set() \
                and (secs == 0 or now - self._room_shown >= 3):
            self._room_shown = now
            vod = getattr(self, "_room_vod_total", 0)
            if vod and not self._fetching_full and not self._late_start:
                self._set_status("busy", "st_room_rec_vod", t=fmt_hms(secs), total=fmt_hms(vod))
                return
            if getattr(self, "_earlier", "") and not self._fetching_full:
                self._set_status("busy", "st_room_rec_earlier", t=fmt_hms(secs), e=self._earlier)
                return
            self._set_status("busy", "st_room_getting_full" if self._fetching_full
                             else "st_room_rec_late" if self._late_start else "st_room_rec", t=fmt_hms(secs))

    def _room_net_wait(self, on, back=""):
        """The status line while the recorder waits for a lost connection; `back` = the line to return to."""
        if not self._room_active or self._room_stop.is_set():
            return
        if on:
            self._set_status("warn", "st_room_net_wait")
        else:
            self._room_shown = 0.0
            if back:
                self._set_status("busy", back)

    def _room_silent(self, on):
        """No new video has arrived for a minute / it arrives again."""
        if not self._room_active or self._room_stop.is_set():
            return
        if on:
            self._set_status("warn", "st_room_silent")
        else:
            self._room_shown = 0.0

    def _room_earlier(self, seconds):
        """The server still had the part before Start was pressed: the recording is not a late one after all."""
        if seconds >= 30:
            self._earlier, self._late_start = fmt_hms(seconds), False

    def _room_converting(self):
        self._room_active = False
        self._room_buttons(True)
        self._prog.set(0); self._set_status("busy", "st_room_converting")

    def _record_beside(self, playlist, path, stop, say, fetch, how):
        """Record the separate sound track of a running broadcast while the picture is recorded. Returns finish(grace): wait up
        to `grace` seconds for the sound to end by itself, then stop it; gives its result (segments, failed, skipped)."""
        own, result = threading.Event(), {"segments": 0, "failed": 0, "skipped": 0}

        def run():
            try:
                result.update(RoomRecorder(playlist, path, own, log=lambda m: say("   [sound] " + m.strip()), fetch=fetch,
                                           idle_end=how.get("idle_end", 180.0)).run())
            except Exception as e:                  # the picture goes on; the final message says there is no sound
                say(f"   The sound track failed: {clean(getattr(e, 'key', '') or str(e))[:150]}", "warn")
        job = threading.Thread(target=run, daemon=True)
        job.start()

        def finish(grace):
            end = time.time() + grace
            while job.is_alive() and time.time() < end and not stop.is_set():
                job.join(0.2)
            own.set()
            job.join(60)
            return result
        return finish

    def _room_done_note(self, res, length_ok, real):
        """How the recording ended -> (status kind, wording key, values)."""
        t = fmt_hms(real or res["seconds"])
        total = getattr(self, "_room_vod_total", 0) or res.get("total", 0)     # a ready recording: its whole length
        if not total and res["seconds"] < min(res.get("elapsed", 0) * 0.2, 300):     # the stream stood still
            return "warn", "st_room_done_short", {"t": t}
        if res["reason"] == "lost" or (res["reason"] == "stopped" and total and res["seconds"] < total - 5):
            if getattr(self, "_late_start", False):
                return "warn", "st_room_done_late_gaps", {"t": t}
            return "warn", "st_room_done_cut", {"t": t, "total": fmt_hms(total or res["seconds"])}
        # pieces that failed + pieces the playlist dropped before we got them (picture, and a separate live sound)
        lost = res["failed"] + (res.get("skipped") or 0) + (res.get("sound_lost") or 0)
        if getattr(self, "_late_start", False) and (lost or not length_ok or res["reason"] == "stalled"):
            return "warn", "st_room_done_late_gaps", {"t": t}  # the missing beginning is never left out of the message
        if lost:
            return "warn", "st_room_done_skipped", {"n": lost}
        if not length_ok:
            return "warn", "st_room_done_check", {"t": t}
        if res["reason"] == "stalled":
            return "warn", "st_room_done_stalled", {"t": t, "m": getattr(self, "_room_idle_min", 3)}
        return "ok", "st_room_done_kept", {"t": t}      # becomes st_room_done once the .ts is removed

    def _has_audio(self, path):
        """True only if ffmpeg finds a sound track in the file (unknown counts as no sound)."""
        try:
            r = subprocess.run([self._ffmpeg, "-hide_banner", "-probesize", "50M", "-analyzeduration", "50M", "-i", path],
                               capture_output=True, text=True, errors="replace", timeout=300, creationflags=NO_WINDOW)
            return bool(re.search(r"Stream #\d+:\d+.*?: Audio:", r.stderr))
        except Exception:
            return False

    def _room_clean_ts(self, ts, mp4, say, sound=""):
        """After a clean recording: if the MP4 has sound and is as long as the .ts, remove the .ts (and the separate sound
        file) - two files with one name confuse the main user. Anything doubtful keeps them. A video without sound is
        never reported as done."""
        note = self._done_note
        if not note:
            return
        if not self._has_audio(mp4):
            self._done_note = ("warn", "st_room_done_noaudio", {})
            say("   WARNING: the MP4 has no sound track; the recorded files were kept", "warn")
            return
        if note[0] != "ok":
            return
        a, b = self._media_seconds(ts, scan=True), self._media_seconds(mp4)
        if a and b and abs(a - b) <= max(2.0, a * 0.01) and os.path.getsize(mp4) > 0:
            try:
                os.remove(ts)
            except OSError as e:
                say(f"   Could not remove the .ts file: {clean(e)[:100]}", "warn")
                if self._late_start:
                    self._done_note = ("warn", "st_room_done_late", note[2])
                return
            say("   MP4 checked (sound and the same length as the recording); the .ts file was removed", "ok")
            if sound:
                try:
                    os.remove(sound)
                except OSError as e:
                    say(f"   Could not remove the separate sound file: {clean(e)[:100]}", "warn")
            self._done_note = (("warn", "st_room_done_late_nofull" if self._wait_nofull else "st_room_done_late", note[2])
                               if self._late_start else ("warn", "st_room_done_stopped", note[2])
                               if getattr(self, "_stopped_by_user", False)
                               else ("ok", "st_room_done_earlier" if getattr(self, "_earlier", "") else "st_room_done", note[2]))
        else:
            say(f"   MP4 length {fmt_hms(b)} vs recording {fmt_hms(a)}: the .ts file was kept", "warn")
            self._done_note = ("warn", "st_room_done_late_gaps" if self._late_start else "st_room_done_check", note[2])

    @staticmethod
    def _keep_awake(on):
        """Ask the system not to go to sleep (the call belongs to the calling thread)."""
        if sys.platform.startswith("linux"):
            _linux_awake(on)
            return
        if sys.platform != "win32":
            return
        try:
            import ctypes
            ctypes.windll.kernel32.SetThreadExecutionState(
                0x80000000 | (0x00000001 if on else 0))      # ES_CONTINUOUS [| ES_SYSTEM_REQUIRED]
        except Exception:
            pass

    def _media_seconds(self, path, scan=False):
        """Length of a media file. A .ts has no length in its header: ffmpeg then GUESSES it
        from size / bitrate (a 2 h 12 min recording was reported as 1 h 56 min). scan=True
        reads the whole file without re-encoding and returns the real last time stamp."""
        if scan:
            try:
                r = subprocess.run([self._ffmpeg, "-v", "error", "-stats", "-i", path, "-c", "copy",
                                    "-f", "null", "-"], capture_output=True, text=True, errors="replace",
                                   timeout=900 + os.path.getsize(path) // (4 * 1024 * 1024),   # ~ +1 s per 4 MB
                                   creationflags=NO_WINDOW)
                t = re.findall(r"time=(\d+):(\d+):(\d+(?:\.\d+)?)", r.stderr)
                if t:
                    return int(t[-1][0]) * 3600 + int(t[-1][1]) * 60 + float(t[-1][2])
            except Exception:
                pass                                   # fall back to the header value below
        try:
            r = subprocess.run([self._ffmpeg, "-hide_banner", "-i", path], capture_output=True,
                               text=True, errors="replace", timeout=120, creationflags=NO_WINDOW)
            m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", r.stderr)
            return int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3]) if m else 0.0
        except Exception:
            return 0.0

    def _room_worker(self, link, stop):
        self._keep_awake(True)                  # no sleep while waiting, recording or converting
        self._room_busy = True
        try:
            self._room_worker_body(link, stop)
        finally:
            self._room_busy = False
            self._keep_awake(False)

    def _room_worker_body(self, link, stop):
        say = lambda m, tag="plain": self.after(0, lambda: self._log(m, tag))
        out = ""
        self._late_start = False
        self._room_vod_total = 0                            # seconds of a recorded video that a room plays (saved whole, faster than real time)
        self._waiting_full = False
        self._fetching_full = False
        self._wait_nofull = False
        self._earlier = ""                                  # how much of the part before Start came from the server
        self._rec_started = False                           # True once video is being saved: "Stop" then asks first
        self._saving_sound = False
        first = {}                                          # what VK said about the video when the recording started
        gc_live = None                                      # refresh function of a school's live stream (video service)
        sound_url = sound = ""                              # a recorded video whose sound is a separate playlist / its file
        live_sound, kinescope_live = "", False              # a running broadcast whose sound is a separate playlist
        url = ""
        fetch = None
        vk_page = "" if is_gc_webinar_link(link) else vk_link_page(link)       # a VK video / live link, no room around it
        vt = ref = ""

        def take_kinescope(embed):
            """Wait for the video of a Kinescope player and set up its recording. False if Stop was pressed first."""
            nonlocal url, fetch, sound_url, live_sound, kinescope_live
            got = gc_wait_for_kinescope(embed, referer_for(link), stop)
            if got is None:
                self.after(0, lambda: self._room_end("st_room_cancel"))
                return False
            url, side, on_air_at_first, whole = got
            fetch = lambda u: gc_fetch(u, "https://kinescope.io")
            if whole:
                self._room_vod_total = whole
                say(f"   The page plays a finished recording ({fmt_hms(whole)}): it is saved from its very start", "info")
                sound_url = side
            else:
                say("   On air")
                live_sound, kinescope_live = side, True
                if on_air_at_first:
                    self._late_start = True
                    say("   The broadcast was already on air when the recording was started: its beginning cannot be recorded", "warn")
            return True

        try:
            if is_gc_webinar_link(link):                       # a school's own webinar page (GetCourse)
                ck = self._cookie_file_for(link)
                cookie = cookie_header_for(ck, link) if ck else ""
                page = gc_read_page(link, cookie, self._ssl_ctx())
                origin = "https://" + urllib.parse.urlparse(link).netloc
                wid = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(link).query)).get("id", "")
                title = ("webinar " + wid).strip()
                auto = gc_auto_info(page)
                self.after(0, lambda: self._set_status("busy", "st_room_wait"))
                if auto:                                       # a recording the school plays on a schedule
                    say("   Webinar page read (scheduled recording; channel + playlist method)")
                    video = gc_wait_for_video(auto, origin, stop)
                    if video is None:
                        self.after(0, lambda: self._room_end("st_room_cancel")); return
                    say("   The school sent the video address")
                    if video.get("embed"):
                        say("   The recording is shown by a Kinescope player")
                        if not take_kinescope(video["embed"]):
                            return
                    else:
                        segs = gc_auto_segments(origin, video, cookie, stop)
                        say(f"   Playlist: {len(segs)} segments, {fmt_hms(sum(d for _, d in segs))}")
                        text = gc_auto_playlist(segs).encode()
                        url = GC_AUTO_URL
                        fetch = lambda u, o=origin, t=text: t if u == GC_AUTO_URL else gc_fetch(u, o)
                elif gc_kinescope_source(page):                    # the school's broadcast is shown by a Kinescope player
                    say("   Webinar page read (the school's live stream is a Kinescope broadcast)")
                    if not take_kinescope(gc_kinescope_source(page)):
                        return
                elif gc_viewer_jwt(page):                          # live through the school's video service
                    jwt = gc_viewer_jwt(page)
                    say("   Webinar page read (the school's live stream goes through its video service)")
                    got = gc_wait_for_live(jwt, origin, stop)
                    if got is None:
                        self.after(0, lambda: self._room_end("st_room_cancel")); return
                    url, on_air_at_first = got
                    say("   On air")
                    if on_air_at_first:
                        self._late_start = True
                        say("   The broadcast was already on air when the recording was started: its beginning is taken from the server, if it still has it", "warn")
                    fetch = lambda u, o=origin: gc_fetch(u, o)
                    in_use = [url]

                    def gc_live(moving=False, j=jwt, o=origin):
                        new = gc_live_refresh(j, o, prefer=in_use[0], moving=moving)
                        if new:
                            in_use[0] = new
                        return new
                else:
                    url, title = gc_webinar_stream(link, cookie, self._ssl_ctx(), page=page)
                    say("   Webinar page read (the school's own broadcast)")
                    if not gc_wait_for_playlist(url, origin, stop):
                        self.after(0, lambda: self._room_end("st_room_cancel")); return
                    say("   On air")
                    fetch = lambda u, o=origin: gc_fetch(u, o)
            elif vk_page:
                self.after(0, lambda: self._set_status("busy", "st_room_wait"))
                say("   A VK video link: " + urllib.parse.urlsplit(vk_page).path)
                got = vk_wait_for_live(vk_page, stop, self._cookie_file_for(vk_page) or "", log=say)
                if got is None:
                    self.after(0, lambda: self._room_end("st_room_cancel")); return
                url, info = got
                vt, ref, title = "vk", vk_page, info.get("title") or ""
                first.update(is_live=info.get("is_live"), duration=info.get("duration"))
                if info.get("is_live") is False:
                    self._room_vod_total = int(info.get("duration") or 0)
                    say("   This is a finished video: it is saved from its very start", "info")
                else:
                    say("   On air")
                    self._late_start = bool(info.get("late"))
                    if self._late_start:
                        say("   The broadcast was already on air when the recording was started: its beginning cannot be recorded", "warn")
            else:
                session = http.cookiejar.CookieJar()
                room, init = room_signin(link, jar=session)
                say("   Signed in to the room")
                if stop.is_set():                              # Stop was pressed while signing in
                    self.after(0, lambda: self._room_end("st_room_cancel")); return
                self.after(0, lambda: self._set_status("busy", "st_room_wait"))
                origin = "https://" + urllib.parse.urlparse(room).netloc
                join = {}
                got = room_wait_for_stream(init, origin, stop, info=join)
                if got is None:
                    self.after(0, lambda: self._room_end("st_room_cancel")); return
                vt, ref, title = got
                say(f"   On air. Video type: {vt or '(none)'}")
                self._late_start = bool(join.get("on_air_at_join"))
                kinescope = (vt or "").lower() in ("ks", "kinescope")
                stored = kinescope or is_disk_setting(ref)       # may be an ordinary recording: looked at before saying "late"
                if self._late_start and not stored:
                    say("   The broadcast was already on air when the recording was started: its beginning cannot be recorded", "warn")
                _p = urllib.parse.urlparse(str(ref))           # no query string, and never the part after the first comma (VK access hash)
                say("   Video setting from the room: " +
                    ((_p.netloc + _p.path) if _p.netloc else str(ref).split(",")[0][:40])[:90])
                if (vt or "").lower() == "vk":
                    say("   Asking VK for the video address...")
                url = stream_from_setting(
                    vt, ref, vk_resolve=lambda r: vk_stream_url(r, self._cookie_file_for(vk_page_url(r)) or "", info_out=first),
                    referer=origin + "/",
                    disk=lambda r: bizon_disk_stream(r, room, init.get("roomid"), session))
                if stored:
                    player = "https://kinescope.io" if kinescope else origin
                    fetch = lambda u, o=player: gc_fetch(u, o)           # its pieces: Referer / Origin as the real player sends
                    try:                                                 # a recording (a playlist with an end) is taken whole, from its start
                        mtext = fetch(url).decode("utf-8", "replace")
                        murl = hls_best_variant(mtext, url) or url
                        ptext = mtext if murl == url else fetch(murl).decode("utf-8", "replace")
                        if "#EXT-X-ENDLIST" in ptext:
                            self._room_vod_total = sum(sg[2] for sg in hls_parse(ptext, murl)["segments"])
                            side = hls_variant_audio(mtext, url, murl) if murl != url else ""
                            if side:                             # picture and sound are two playlists: both are saved
                                url, sound_url = murl, side
                    except Exception:
                        self._room_vod_total = 0
                    if self._room_vod_total:
                        self._late_start = False
                        say(f"   The room plays an ordinary recorded video ({fmt_hms(self._room_vod_total)}): it is saved from its very start, faster than real time", "info")
                    elif self._late_start:
                        say("   The broadcast was already on air when the recording was started: its beginning cannot be recorded", "warn")
                if first.get("is_live") is False and self._late_start:
                    self._late_start = False             # an ordinary (pre-recorded) video shown as "live": it is recorded whole
                    say("   VK shows this as an ordinary video, not a running broadcast: it is recorded from its start", "info")
            if url != GC_AUTO_URL:
                say("   Playlist address: " + urllib.parse.urlparse(url).netloc + urllib.parse.urlparse(url).path)
            stem = safe_name(title) or "webinar"
            out = unique_path(self._dl_dir, stem, ".ts")
            say("   Recording to: " + os.path.basename(out))
            self._rec_started = True
            if sound_url:                                       # the small sound track first: whatever happens to the
                sound = unique_path(self._dl_dir, os.path.splitext(os.path.basename(out))[0] + " (sound)", ".ts")  # picture later
                say("   The sound is a separate track: it is saved first")
                self.after(0, lambda: self._set_status("busy", "st_room_rec_sound"))
                self._saving_sound = True
                ares = RoomRecorder(sound_url, sound, stop, log=say, fetch=fetch,
                                    waiting=lambda on: self.after(0, lambda: self._room_net_wait(on, "st_room_rec_sound"))).run()
                self._saving_sound = False
                if not (ares["reason"] == "endlist" and ares["segments"] and not ares["failed"]):
                    try: os.remove(sound)
                    except OSError: pass
                    if ares["reason"] == "stopped":
                        self.after(0, lambda: self._room_end("st_room_cancel"))
                    else:
                        key = "room_err_disk" if ares["reason"] == "disk" else "room_err_sound"
                        self.after(0, lambda: self._room_fail(key))
                    return
            self.after(0, lambda: self._room_progress(0))
            renew = {}
            self._room_idle_min = 3
            if not is_gc_webinar_link(link) and (vt or "").lower() == "vk" and not (vk_page and first.get("is_live") is False):
                # VK: the stream address is asked for again every 20 minutes and whenever the stream looks stuck; a pause in
                # the broadcast does not end the recording (15 minutes without a piece do); "no longer live" = the end.
                renew = dict(refresh=lambda: stream_from_setting(
                    vt, ref, vk_resolve=lambda r: vk_stream_url(r, self._cookie_file_for(vk_page_url(r)) or "", live_only=True)),
                    refresh_every=20 * 60.0, idle_end=15 * 60.0)
                self._room_idle_min = 15
            if gc_live:                                    # school live stream: the address is asked for again like VK's
                renew = dict(refresh=gc_live, stuck=lambda: gc_live(moving=True), refresh_every=20 * 60.0,
                             idle_end=15 * 60.0, refresh_stale=20.0, follow_master=True, numbered=True,
                             silent=lambda on: self.after(0, lambda: self._room_silent(on)),
                             earlier=lambda sec: self.after(0, lambda: self._room_earlier(sec)))
                self._room_idle_min = 15
            if kinescope_live:                             # a pause in the broadcast does not end the recording
                renew = dict(idle_end=15 * 60.0)
                self._room_idle_min = 15
            side_job = None
            if live_sound:                                 # picture and sound of a running broadcast are saved side by side
                sound = unique_path(self._dl_dir, os.path.splitext(os.path.basename(out))[0] + " (sound)", ".ts")
                say("   The sound is a separate track: picture and sound are saved at the same time")
                side_job = self._record_beside(live_sound, sound, stop, say, fetch, renew)
            try:
                rec = RoomRecorder(url, out, stop, log=say, fetch=fetch,
                                   waiting=lambda on: self.after(0, lambda: self._room_net_wait(on)),
                                   progress=lambda n, s, f: self.after(0, lambda: self._room_progress(s)), **renew)
                res = rec.run()
            except BaseException:
                if side_job:
                    side_job(0)                            # the sound stops with the picture
                raise
            if side_job:
                got_sound = side_job(LIVE_SOUND_GRACE if res["reason"] == "endlist" else 0)
                if not got_sound["segments"]:
                    say("   The sound track could not be saved", "warn")
                    try: os.remove(sound)
                    except OSError: pass
                    sound = ""
                else:
                    lost = got_sound["failed"] + got_sound.get("skipped", 0)
                    if res["reason"] == "endlist" and got_sound.get("reason") != "endlist":
                        lost += 1                          # the picture is complete, the sound had to be cut off
                    if lost:
                        say(f"   The sound is not complete ({got_sound['failed']} piece(s) failed, "
                            f"{got_sound.get('skipped', 0)} dropped, ended: {got_sound.get('reason')})", "warn")
                        # said in the final message, but not part of the picture's expected length
                        res["sound_lost"] = lost
            # A VK broadcast that ended and whose beginning is missing (we came late, or pieces were dropped): VK publishes the
            # whole broadcast as a normal video a while after the end. Wait for it, record it and keep it instead of the partial one.
            # Any problem in this block must never cost the partial recording: it is logged and the MP4 is made as usual.
            if (not is_gc_webinar_link(link) and (vt or "").lower() == "vk" and res["segments"]
                    and first.get("is_live") is not False
                    and (res["reason"] in ("endlist", "ended", "lost") or (res["reason"] == "stalled" and self._late_start))
                    and (self._late_start or res["failed"] or res.get("skipped"))):
                try:
                    cookie_vk = lambda r: self._cookie_file_for(vk_page_url(r)) or ""
                    margin = 30.0 if self._late_start else 1.0      # a lost piece only: VK's video is about as long as ours
                    hrs = VK_FULL_WAIT_MIN // 60
                    total_wait = VK_FULL_WAIT_MIN * 60
                    self._waiting_full = True
                    self.after(0, lambda: self._set_status("busy", "st_room_wait_full", h=hrs, w=fmt_hms(0), r=fmt_hms(total_wait)))
                    say("   The recording is not complete: waiting for VK to publish the full recording", "info")
                    got_full = vk_wait_for_full(
                        ref, res["seconds"], stop, log=say,
                        resolve=lambda r, s_: vk_full_recording_url(r, s_, cookie_vk(r), margin),
                        progress=lambda n, w: self.after(0, lambda: self._set_status(
                            "busy", "st_room_wait_full", h=hrs, w=fmt_hms(w), r=fmt_hms(max(0, total_wait - w)))))
                    self._waiting_full = False
                    if got_full and not stop.is_set():
                        out2 = unique_path(self._dl_dir, stem + " (full)", ".ts")
                        say("   Recording the full video to: " + os.path.basename(out2))
                        self._fetching_full = True
                        self.after(0, lambda: self._room_progress(0))
                        res2 = RoomRecorder(got_full[0], out2, stop, log=say,
                                            waiting=lambda on: self.after(0, lambda: self._room_net_wait(on)),
                                            progress=lambda n, s_, f: self.after(0, lambda: self._room_progress(s_))).run()
                        self._fetching_full = False
                        if res2["reason"] == "stopped":
                            say("   Stopped while the full recording was being fetched: the live recording is kept", "warn")
                            try: os.remove(out2)
                            except OSError: pass
                            raise StopIteration                  # leaves the block; the partial recording is converted below
                        self.after(0, lambda: self._set_status("busy", "st_room_checking"))
                        real2 = self._media_seconds(out2, scan=True) if res2["segments"] else 0
                        whole = bool(real2) and abs(real2 - res2["seconds"]) <= max(5.0, res2["seconds"] * 0.01)
                        if (res2["segments"] and not res2["failed"] and res2["reason"] == "endlist" and whole
                                and res2["seconds"] >= res["seconds"] - 5 and self._has_audio(out2)):
                            removed = True
                            try: os.remove(out)                # the partial live recording is no longer needed
                            except OSError: removed = False
                            if removed:
                                final = unique_path(self._dl_dir, stem, ".ts")
                                try:
                                    os.replace(out2, final); out2 = final
                                except OSError:
                                    pass
                                say("   The full recording is saved; the partial live recording was removed", "ok")
                            else:
                                say("   The full recording is saved; the partial live file could not be removed and stays beside it", "warn")
                            out, res, self._late_start = out2, res2, False
                        else:
                            say("   The full recording could not be saved completely: the live recording is kept", "warn")
                            self._wait_nofull = True
                            try: os.remove(out2)
                            except OSError: pass
                    elif not stop.is_set():
                        self._wait_nofull = True
                except StopIteration:
                    self._fetching_full = False; self._waiting_full = False
                except Exception as e:
                    self._fetching_full = False; self._waiting_full = False
                    self._wait_nofull = True
                    say("   Could not get VK's full recording (" + clean(e)[:120] + "): the live recording is kept", "warn")
        except RoomError as e:
            try:
                empty = not (out and os.path.isfile(out) and os.path.getsize(out))
                if empty and out and os.path.isfile(out):
                    os.remove(out)                         # nothing was recorded: no empty file is left behind
                if empty and sound and os.path.isfile(sound):
                    os.remove(sound)                       # sound without any picture is of no use
            except OSError:
                pass
            if stop.is_set():                              # the user already said stop: no red error
                self.after(0, lambda: self._room_end("st_room_cancel")); return
            self.after(0, lambda e=e: self._room_fail(e.key, **e.info)); return
        except Exception as e:
            say("   Unexpected error: " + clean(e)[:200], "err")
            self.after(0, lambda: self._room_fail("room_err_unexpected")); return
        say(f"   Recording finished ({res['reason']}): {res['segments']} segments, "
            f"{fmt_hms(res['seconds'])}, {res['failed']} failed", "info")
        if res["reason"] == "disk":                    # a write error is not an internet problem
            if res["segments"]:
                name = os.path.basename(out)
                self.after(0, lambda: self._room_fail("room_err_disk_part", name=name))
            else:
                try: os.remove(out)
                except OSError: pass
                self.after(0, lambda: self._room_fail("room_err_disk"))
            return
        if res["segments"] == 0:
            for p in (out, sound):
                try: os.remove(p)
                except OSError: pass
            if res["reason"] == "stopped":             # stopped before any video: not an error
                self.after(0, lambda: self._room_end("st_room_cancel"))
            else:
                self.after(0, lambda: self._room_fail("st_room_nothing"))
            return
        self.after(0, self._room_converting)
        mp4 = unique_path(self._dl_dir, os.path.splitext(os.path.basename(out))[0], ".mp4")
        real = self._media_seconds(out, scan=True)  # the file's length must match the segments
        expect = room_expected_seconds(res)
        length_ok = not (real and abs(real - expect) > max(5.0, expect * 0.01))
        if res.get("skipped"):
            say(f"   {res['skipped']} piece(s) dropped out of the playlist before they could be fetched: the video has short gaps", "warn")
        if length_ok:
            say(f"   Length check OK: {fmt_hms(real or res['seconds'])}", "ok")
        else:
            say(f"   WARNING: file length {fmt_hms(real)} differs from the segments' "
                f"{fmt_hms(expect)}", "warn")
        self._stopped_by_user = res["reason"] == "stopped"   # said in the final message
        self._done_note = self._room_done_note(res, length_ok, real)
        self._convert_worker(out, mp4, after_ok=lambda m: self._room_clean_ts(out, m, say, sound), sound=sound)

    # ── CONVERT TO MP4 ─────────────────────────────────────────────────────

    def _convert_mp4(self):
        """Turn a recording (.mkv / .ts ...) into .mp4 without re-encoding, so a
        live-webinar recording plays everywhere. The original is never touched
        and an existing file is never overwritten."""
        if self._running:
            self._set_status("warn", "busy"); return
        if not self._ffmpeg:
            self._set_status("warn", "d_ffmpeg", action="ffmpeg"); return
        src = filedialog.askopenfilename(
            parent=self, title=self.t("conv_pick"), initialdir=self._dl_dir,
            filetypes=[(self.t("conv_types"), "*.mkv *.ts *.flv *.webm *.mov *.avi *.m4v *.wmv"),
                       ("All", "*.*")])
        if not src:
            return
        stem = os.path.splitext(src)[0]
        out, n = stem + ".mp4", 1
        while os.path.exists(out):                # never overwrite (also covers an .mp4 source)
            out = f"{stem} ({n}).mp4"; n += 1
        self._running = True
        self._set_busy(True, "converting")
        self._prog.set(0); self._set_status("busy", "st_converting_nopct")
        self._log("─" * 70); self._log(f"Convert to MP4: {os.path.basename(src)}", "info")
        sound = sound_beside(src)                 # a webinar whose sound was saved as a second file
        if sound:
            self._log(f"   With its sound file: {os.path.basename(sound)}", "info")
        threading.Thread(target=self._convert_job, args=(src, out, sound), daemon=True).start()

    @stays_awake
    def _convert_job(self, src, out, sound):
        """A conversion the user asked for (the recorder has its own protection from sleep)."""
        self._convert_worker(src, out, sound=sound)

    def _convert_worker(self, src, out, after_ok=None, sound=""):
        """src -> out (.mp4). `sound` = a second file that holds the sound track of the picture in src."""
        ff = self._ffmpeg
        total = 0.0
        try:                                       # length of the video, from ffmpeg's own banner
            r = subprocess.run([ff, "-hide_banner", "-i", src], capture_output=True, text=True,
                               errors="replace", timeout=60, creationflags=NO_WINDOW)
            m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", r.stderr)
            if m:
                total = int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3])
        except Exception:
            pass
        tmp = out + ".part"
        err, last = "", 0.0
        # 1st try: copy picture and sound untouched (fast, no loss);
        # 2nd try: copy the picture, re-encode only the sound (e.g. Opus -> AAC)
        for audio in (["-c:a", "copy"], ["-c:a", "aac", "-b:a", "160k"]):
            if getattr(self, "_closing", False):
                break
            two = ["-i", sound] if sound else []
            # two files of one broadcast: their own time stamps say what belongs together (a live sound track may begin a
            # few seconds earlier or later than the picture), so they are kept and only shifted together to start at zero
            keep = ["-copyts"] if sound else []
            cmd = [ff, "-hide_banner", "-nostats", "-loglevel", "error", "-progress", "pipe:1", *keep,
                   "-i", src, *two, "-map", "0:v:0?", "-map", "1:a:0" if sound else "0:a:0?", "-c:v", "copy", *audio,
                   *(["-shortest", "-avoid_negative_ts", "make_zero"] if sound else []),
                   "-movflags", "+faststart", "-f", "mp4", "-y", tmp]
            try:
                import tempfile
                ef = tempfile.TemporaryFile()                  # a full stderr pipe would stop ffmpeg and hang the loop below
                p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=ef,
                                     text=True, errors="replace", creationflags=NO_WINDOW)
                self._conv_proc, self._conv_tmp = p, tmp
                shift = None                               # kept time stamps of a live broadcast may start at hours, not zero
                for line in p.stdout:
                    if total and line.startswith(("out_time_us=", "out_time_ms=")):
                        try:
                            at = int(line.split("=")[1]) / 1e6
                        except ValueError:
                            continue
                        if shift is None:
                            shift = at if at > total * 1.5 else 0.0
                        pct = max(0, min(99, int((at - shift) * 100 / total)))
                        if time.time() - last > 0.4:
                            last = time.time()
                            self.after(0, lambda v=pct: self._conv_progress(v))
                code = p.wait()
                self._conv_proc = None
                ef.seek(0); err = ef.read().decode("utf-8", "replace"); ef.close()
            except Exception as e:
                err, code = str(e), 1
            if code == 0 and os.path.isfile(tmp) and os.path.getsize(tmp) > 0:
                try:
                    os.replace(tmp, out)
                except OSError as e:
                    err, code = str(e), 1
                else:
                    if after_ok:                           # runs here, before the result is shown
                        try: after_ok(out)
                        except Exception as e: self.after(0, lambda e=e: self._log(f"   after-conversion step failed: {clean(e)[:120]}", "warn"))
                    self.after(0, lambda: self._conv_done(out)); return
        try:
            if os.path.exists(tmp): os.remove(tmp)
        except OSError:
            pass
        if getattr(self, "_closing", False):       # the window is gone: nothing left to say
            return
        self.after(0, lambda e=err: self._conv_fail(e))

    def _conv_progress(self, pct):
        if self._running:
            self._prog.set(pct); self._set_status("busy", "st_converting", pct=pct)

    def _conv_done(self, out):
        self._running = False
        self._set_busy(False); self._prog.set(100)
        self._last_conv = out
        self._log(f"✔  Converted: {os.path.basename(out)}", "ok")
        note, self._done_note = self._done_note, None
        if note:                                   # a room recording says how it ended
            self._set_status(note[0], note[1], action="convfolder", **note[2])
        else:
            self._set_status("ok", "st_converted", action="convfolder")

    def _conv_fail(self, err):
        self._done_note = None
        self._running = False
        self._set_busy(False); self._prog.set(0)
        self._log("✘  Conversion failed: " + clean(err)[:300], "err")
        self._set_status("err", "st_conv_failed", action="details")

    def _start_download(self):
        url = self._url_var.get().strip()
        if not url:
            self._set_status("warn", "no_link"); return
        if not url.startswith("http"):
            self._set_status("warn", "not_link"); return
        if self._running:
            self._set_status("warn", "busy"); return
        audio = self._mode_var.get() == "audio"
        if audio and not self._ffmpeg:              # the MP3 is made by ffmpeg
            self._set_status("warn", "d_ffmpeg_audio", action="ffmpeg"); return
        self._audio_run = audio
        self._running = True; self._batch = None
        self._set_busy(True)
        self._prog.set(0); self._set_status("busy", "st_starting"); self._log("─" * 70)
        threading.Thread(target=self._dl_worker, args=(url,), daemon=True).start()

    def _cached(self, key, make, ttl=90):
        """Keep a lookup for a short time: the link check and the download that
        follows it ask for the same page and the same players."""
        hit = self._lookup_cache.get(key)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
        val = make()
        if val:
            self._lookup_cache[key] = (time.time(), val)
        return val

    def _cookie_file_for(self, url):
        """The login file for this site: the chosen one if it covers the host,
        else any found file that does (e.g. one made by the sign-in window),
        else the chosen / newest one as before."""
        host = host_of(url)
        first = self._cookies_file if (self._cookies_file and os.path.isfile(self._cookies_file)) else ""
        cands = ([first] if first else []) + [p for p, _, _ in self._cookie_files if p != first]
        for p in cands:
            if any(host and (host == d or host.endswith("." + d)) for d in cookie_domains(p)):
                return p
        return first or self._auto_cookie

    def _page_html(self, page_url):
        """The text of a page, fetched with this site's cookies: course pages show their
        players only to a logged-in user. '' if it cannot be read (logged)."""
        hdrs = {"User-Agent": UA}
        ck = self._cookie_file_for(page_url)
        if ck and os.path.isfile(ck):
            h = cookie_header_for(ck, page_url)
            if h:
                hdrs["Cookie"] = h
        try:
            req = urllib.request.Request(page_url, headers=hdrs)
            with open_url(req, 25, self._ssl_ctx()) as r:
                return r.read().decode("utf-8", errors="ignore")
        except Exception as e:
            self.after(0, lambda err=clean(e)[:160]:
                       self._log(f"   Could not read the page: {err}", "warn"))
            return ""

    def _find_embeds(self, page_url):
        """Players in a page the extractors don't know (see find_players)."""
        return self._cached(("page", page_url), lambda: find_players(self._page_html(page_url)))

    def _resolve_player(self, target, referer):
        """(address, title) to give yt-dlp for a player address. The one place
        that knows the Kinescope trap: yt-dlp takes the stream address out of
        the player page without decoding its HTML / JSON escapes, so the
        signature is wrong and Kinescope answers 403. A Kinescope embed is
        therefore replaced by its decoded stream address. Anything else is
        returned unchanged."""
        if "kinescope.io/embed/" not in target:
            return target, ""
        got = self._cached(("kin", target, referer), lambda: kinescope_stream(
            target, referer or "https://kinescope.io/", self._ssl_ctx()))
        if not got:
            self.after(0, lambda: self._log("   Kinescope: no stream address in the player "
                                            "page - trying the player address itself", "warn"))
            return target, ""
        self.after(0, lambda t=got[1]: self._log(f"   Kinescope: {t}", "info"))
        return got

    def _with_embed(self, fn, make_base, url, note=True, meta=None):
        """_attempt on the address; if the site isn't supported, retry with the
        players embedded in the page (all of them), sending the page as Referer.
        Returns the first success. `meta` (a dict, optional) receives
        meta["count"] = players found, meta["title"] = the first one's name,
        meta["failed"] = players that failed. A player that fails does not stop
        the others; the error is raised only when none worked."""
        meta = meta if meta is not None else {}
        meta["count"] = 0; meta["title"] = ""; meta["failed"] = 0
        if "kinescope.io/embed/" in url:                 # a player address pasted directly
            embs, ref = [(url, "kinescope")], None
        else:
            if is_gc_webinar_link(url) and gc_is_broadcast_page(self._page_html(url)):
                raise RuntimeError("webinar broadcast page")      # _diagnose sends the user to "Record a webinar"
            try:
                return self._attempt(fn, make_base(None), url, note)
            except Exception as e:
                if "unsupported url" not in clean(e).lower() or find_players(url):
                    raise
                embs, ref = self._find_embeds(url), referer_for(url)
                if not embs:
                    # no login (private lesson) or not a video page: _diagnose says both
                    raise RuntimeError("no video players found in the page") from e
                self.after(0, lambda: self._log(f"   {len(embs)} player(s) found in the page",
                                                "info"))
        meta["count"] = len(embs)
        # GetCourse's own "title" is a hash, and several parts would overwrite
        # each other's names: name them after the page instead
        slug = safe_name(url.split("?")[0].rstrip("/").rsplit("/", 1)[-1]) or "video"
        first, used, last_err = None, set(), None
        for k, (emb, kind) in enumerate(embs, 1):
            base = make_base(ref)
            target, title = self._resolve_player(emb, ref) if kind == "kinescope" else (emb, "")
            if k == 1:
                meta["title"] = title
            if "outtmpl" in base:
                name = ""
                if title:
                    name = safe_name(title)
                elif kind == "gcstream":
                    name = ("webinar " + dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query)).get("id", "")).strip()
                elif kind == "getcourse" or len(embs) > 1:
                    name = f"{slug} - {k}" if len(embs) > 1 else slug
                if name:
                    if name in used:
                        name = f"{name} - {k}"
                    used.add(name)
                    base["outtmpl"] = os.path.join(os.path.dirname(base["outtmpl"]),
                                                   name + ".%(ext)s")
            try:
                res = self._attempt(fn, base, target, note)
            except Exception as e:
                meta["failed"] += 1; last_err = e
                self.after(0, lambda k=k, err=clean(e)[:160]:
                           self._log(f"   Player {k} failed: {err}", "warn"))
                continue
            if first is None:
                first = res
            if "outtmpl" not in base:
                break               # a link check only needs the first one
        if first is None:
            raise last_err
        return first

    @stays_awake
    def _dl_worker(self, url):
        self._open_dir = ""
        def make_base(ref):
            b = self._base_opts(referer=ref, audio=self._audio_run)
            b["progress_hooks"] = [self._hook]
            return b
        self.after(0, lambda: self._log(f"►  {referer_for(url) or url}", "info"))
        def go(o, u):
            def run(o2):
                with yt_dlp.YoutubeDL(o2) as y:
                    i = y.extract_info(u, download=True)    # one extraction: info and download
                    self.after(0, lambda t=(i or {}).get("title", "?"): self._log(f"   {t}"))
            if vk_link_page(url):
                o = dict(o, match_filter=refuse_live)
            run_into_free_names(o, run)                     # a file with the same name is never overwritten: "name (1)"
            return True
        meta = {}
        try:
            self._with_embed(go, make_base, url, meta=meta)
            ok, n = meta["count"] - meta["failed"], meta["count"]
            self.after(0, lambda: self._dl_done(ok, n))
        except Exception as e:
            self.after(0, lambda err=str(e): self._dl_fail(err))

    def _dl_done(self, ok=0, n=0):
        audio, self._audio_run = self._audio_run, False
        self._running = False
        self._set_busy(False)
        self._prog.set(100)
        if n and ok < n:                    # some players of the page failed
            self._set_status("warn", "st_done_n_audio" if audio else "st_done_part",
                             action="folder", ok=ok, n=n)
        else:
            self._set_status("ok", "st_done_audio" if audio else "st_done",
                             action="folder")

    def _open_folder(self, path):
        try:
            if sys.platform == "win32": os.startfile(path)
            elif sys.platform == "darwin": subprocess.run(["open", path])
            else: subprocess.run(["xdg-open", path])
        except Exception:
            pass

    def _dl_fail(self, msg):
        self._audio_run = False
        self._running = False
        self._set_busy(False)
        self._prog.set(0)
        key, tag, action = self._diagnose(msg)
        if key == "d_not_yet" and vk_link_page(self._url_var.get()):
            action = "room"
        self._log("✘  " + T["en"][key], "err")
        self._log("   " + clean(msg)[:300], "plain")
        self._set_status(tag, key, action=action)

    # ══════════════════════════════════════════════════════════
    #  SCANNER
    # ══════════════════════════════════════════════════════════

    def _render_scan_info(self):
        key, kw = self._scan_state
        ok = key in ("scan_found", "list_loaded")
        self._scan_lbl.config(text=self.t(key, **kw) if key else "",
                              fg=C["green_text"] if ok else
                                 C["muted"] if key in ("looking", "scan_reading") else C["orange"])

    def _set_scan_info(self, key, **kw):
        self._scan_state = (key, kw); self._render_scan_info()

    def _start_scan(self):
        url = self._page_var.get().strip()
        if not url:
            self._set_scan_info("no_page"); return
        if self._scanning: return
        self._page_url = url; self._scanning = True
        _recolor(self._scan_btn, C["disabled"])
        self._scan_btn.config(state=tk.DISABLED, text=self.t("looking"))
        self._scan_list.clear(); self._set_scan_info("looking")
        self._log("─" * 70); self._log(f"Scan: {url}", "info")
        threading.Thread(target=self._scan_worker, args=(url,), daemon=True).start()

    def _scan_worker(self, page_url):
        found, seen = [], set()
        def add(u, s, t, **extra):
            u = u.replace("&amp;", "&")
            if u not in seen: seen.add(u); found.append(dict(url=u, site=s, title=t, **extra))

        # ── Guard: a homepage / feed has nothing specific to scan ────────────
        if is_bare_domain(page_url):
            self.after(0, lambda: self._log(
                "This is the site's front page, not a video page.", "warn"))
            self.after(0, lambda: self._scan_done([], "scan_front"))
            return

        # ── Native platform pages go straight to yt-dlp ─────────────────────
        # VK, YouTube channels, Vimeo showcases etc. are JavaScript apps: the
        # HTML you get over HTTP is an empty shell, so regexes find nothing
        # no matter how good they are. yt-dlp's extractors understand them.
        if native_listing_url(page_url):
            self.after(0, lambda: self._log(
                "Video-platform page — using the site extractor instead of "
                "reading the HTML", "info"))
            targets = vk_listing_variants(page_url) if is_vk(page_url) else []
            targets = targets or url_variants(page_url) or [page_url]

            for tgt in targets:
                try:
                    o = self._base_opts(info_only=True)
                    ck0 = self._cookies_file or self._auto_cookie
                    if ck0 and os.path.isfile(ck0):
                        o["cookiefile"] = widen_vk_cookies(ck0) if is_vk(tgt) else ck0
                    o.update(extract_flat="in_playlist", ignoreerrors=True,
                             playlistend=200)
                    with yt_dlp.YoutubeDL(o) as y:
                        info = y.extract_info(tgt, download=False)
                    if not info:
                        continue
                    entries = info.get("entries")
                    if entries is None:
                        entries = [info]
                    for e in entries:
                        if not e:
                            continue
                        u = e.get("url") or e.get("webpage_url") or e.get("id")
                        if not u:
                            continue
                        if not str(u).startswith("http") and is_vk(tgt):
                            u = f"https://vk.com/video{u}"
                        add(str(u), e.get("extractor_key", "Video"),
                            e.get("title") or str(u)[:56])
                    if found:
                        self.after(0, lambda n=len(found), h=host_of(tgt):
                                   self._log(f"✔  {n} video(s) listed via {h}", "ok"))
                        break
                except Exception as e:
                    self.after(0, lambda err=clean(e)[:120]:
                               self._log(f"   ⤷ {err}", "warn"))

            if found:
                self.after(0, lambda f=found[:]: self._scan_done(f))
                return
            self.after(0, lambda: self._log(
                "The site extractor returned nothing — falling back to reading "
                "the page HTML", "warn"))

        if is_gc_webinar_link(page_url) and gc_is_broadcast_page(self._page_html(page_url)):
            self.after(0, lambda: self._scan_done([], "scan_webinar"))     # one broadcast, saved by "Record a webinar"
            return

        # ── Generic pages: fetch HTML and pattern-match embeds ───────────────
        hdrs = {"User-Agent": UA, "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8"}
        ck = self._cookie_file_for(page_url)
        if ck and os.path.isfile(ck):
            use = widen_vk_cookies(ck) if is_vk(page_url) else ck
            hdr = cookie_header_for(use, page_url)
            if hdr:
                hdrs["Cookie"] = hdr
                ncook = hdr.count("=")
                self.after(0, lambda n=ncook:
                           self._log(f"Sending {n} cookie(s) scoped to this site", "info"))

        html = ""
        try:
            req = urllib.request.Request(page_url, headers=hdrs)
            with open_url(req, 25, self._ssl_ctx()) as r:
                html = r.read().decode("utf-8", errors="ignore")
            self.after(0, lambda n=len(html): self._log(f"✔  Page loaded ({n:,} bytes)", "ok"))
        except Exception as e:
            key, tag, _ = self._diagnose(str(e))
            self.after(0, lambda mm=f"{T['en'][key]}  ({clean(e)[:120]})", tt=tag:
                       self._log(mm, tt))

        if html:
            for src in re.findall(
                    r'(?:src|data-src)=["\']([^"\']*player\.vimeo\.com/video/[^"\']+)["\']', html):
                v = re.search(r'/video/(\d+)', src)
                add(src, "Vimeo", f"Vimeo {v.group(1)}" if v else "Vimeo")
            for vid, h in re.findall(
                    r'vimeo(?:\.com)?[/_-]?(?:video/)?(\d{8,12})'
                    r'(?:[/?&](?:h=)?([0-9a-f]{8,12}))?', html):
                add(f"https://vimeo.com/{vid}/{h}" if h else f"https://vimeo.com/{vid}",
                    "Vimeo", f"Vimeo {vid}")
            for v in re.findall(r'data-vimeo-id=["\'](\d+)["\']', html):
                add(f"https://vimeo.com/{v}", "Vimeo", f"Vimeo {v}")
            for v in re.findall(r'youtube\.com/embed/([a-zA-Z0-9_-]{11})', html):
                add(f"https://www.youtube.com/watch?v={v}", "YouTube", f"YouTube {v}")
            for v in re.findall(r'youtu\.be/([a-zA-Z0-9_-]{11})', html):
                add(f"https://www.youtube.com/watch?v={v}", "YouTube", f"YouTube {v}")
            for v in re.findall(r'["\']([^"\']+\.(?:mp4|m3u8|webm)(?:\?[^"\']*)?)["\']', html):
                if v.startswith("http"):
                    add(v, "Direct", v.split("/")[-1].split("?")[0][:56])
            for v in re.findall(r'vk(?:video)?\.(?:com|ru)/(?:video|live)(-?\d+_\d+)', html):
                add(f"https://vk.com/video{v}", "VK", f"VK {v}")
            for v in re.findall(r'(https?://[^"\']*video_ext\.php[^"\']+)', html):
                add(v, "VK", "VK embed")
            slug = page_url.split("?")[0].rstrip("/").rsplit("/", 1)[-1] or "video"
            for k, (v, kind) in enumerate(find_players(html), 1):
                if kind == "getcourse":     # its own title is a hash: name it after the page
                    add(v, "GetCourse", f"{k:02d} {slug}", named=True, pos=k)
                elif kind == "gcstream":
                    add(v, "Webinar", f"webinar {dict(urllib.parse.parse_qsl(urllib.parse.urlparse(page_url).query)).get('id', '')}".strip())
                else:
                    add(v, "Kinescope", f"Kinescope {v.rsplit('/', 1)[-1]}")

        if html and not found:
            try:
                self._gc_course_scan(page_url, html, hdrs, add)
            except Exception as e:
                self.after(0, lambda err=clean(e)[:120]: self._log(f"   Course page: reading stopped: {err}", "warn"))

        if not found:
            try:
                def gen(o, u):
                    o = dict(o); o.update(extract_flat=True, ignoreerrors=True)
                    with yt_dlp.YoutubeDL(o) as y:
                        return y.extract_info(u, download=False)
                i, _ = self._attempt(gen, self._base_opts(info_only=True), page_url, note=False)
                if i:
                    for e in i.get("entries", [i]):
                        if e and e.get("url"):
                            add(e["url"], e.get("extractor_key", "?"),
                                e.get("title", e["url"][:56]))
            except Exception:
                pass

        self.after(0, lambda f=found[:]: self._scan_done(f))

    def _gc_course_scan(self, page_url, html, hdrs, add):
        """A GetCourse course page lists lessons but holds no players: open each lesson page
        (with the login) and take its players. A "folder" page with no lessons of its own is
        followed into its sub-courses. At most 150 lessons; a short pause between pages."""
        m = re.match(r"https?://[^/]+", page_url)
        if not m:
            return
        base = m.group(0)
        def get(u):
            with open_url(urllib.request.Request(u, headers=hdrs), 25, self._ssl_ctx()) as r:
                return r.read().decode("utf-8", errors="ignore")
        main = gc_course_title(html)
        groups = []                         # [(folder inside the download folder, [(lesson page, title)])]
        own = gc_lesson_links(html, base)
        if own:
            groups.append((main, own))
        else:                               # a "folder" page: its sub-courses hold the lessons
            for sub in gc_substreams(html, base, page_url)[:15]:
                try:
                    sub_html = get(sub)
                    sub_lessons = gc_lesson_links(sub_html, base)
                    if sub_lessons:
                        groups.append((os.path.join(main, gc_course_title(sub_html)[:40].strip()), sub_lessons))
                except Exception as e:
                    self.after(0, lambda err=clean(e)[:100]: self._log(f"   Could not read a sub-course: {err}", "warn"))
                time.sleep(0.3)
        all_n = sum(len(g[1]) for g in groups)
        total = min(150, all_n)
        if not total:
            return
        if all_n > total:
            self.after(0, lambda n=all_n, k=total: self._log(
                f"Course page: {n} lessons found, only the first {k} are read", "warn"))
        self.after(0, lambda n=total: self._log(f"Course page: reading {n} lesson page(s) one by one", "info"))
        done = 0
        for folder, lessons in groups:
            for i, (lu, lt) in enumerate(lessons, 1):
                if done >= total:
                    return
                done += 1
                self.after(0, lambda d=done, n=total: self._set_scan_info("scan_reading", i=d, n=n))
                try:
                    players = find_players(get(lu))
                except Exception as e:
                    self.after(0, lambda d=done, err=clean(e)[:100]: self._log(f"   Lesson {d}: could not read the page: {err}", "warn"))
                    continue
                for j, (v, kind) in enumerate(players, 1):
                    title = f"{i:02d} {lt}" + (f" ({j})" if len(players) > 1 else "")
                    add(v, {"getcourse": "GetCourse", "gcstream": "Webinar"}.get(kind, "Kinescope"), title,
                        named=True, pos=i, referer=lu, folder=folder)
                if done % 10 == 0:
                    self.after(0, lambda d=done, n=total: self._log(f"   {d} of {n} lesson pages read", "info"))
                time.sleep(0.3)

    def _scan_done(self, found, reason=None):
        self._scanning = False
        _recolor(self._scan_btn, C["blue"])
        self._scan_btn.config(state=tk.NORMAL, text=self.t("find"))
        if not found:
            self._set_scan_info(reason or "scan_none")
            self._log("✘  Nothing found", "warn")
        else:
            self._set_scan_info("scan_found", n=len(found), folder=self._dir_name())
            self._log(f"✔  {len(found)} video(s) found", "ok")
            for v in found:
                self._scan_list.add(v["url"], v["site"], v["title"],
                                    **{k: v[k] for k in ("named", "pos", "referer", "folder") if k in v})

    def _open_list(self):
        """Fill the tick-list from a .txt / .json file of links instead of a scan."""
        if self._scanning or self._running:
            self._set_status("warn", "busy"); return
        p = filedialog.askopenfilename(parent=self, title=self.t("list_pick"),
                                       initialdir=os.path.join(HOME, "Downloads"),
                                       filetypes=[("Text / JSON", "*.txt *.json"),
                                                  ("All", "*.*")])
        if not p:
            return
        links = read_link_list(p)
        if not links:
            self._set_scan_info("list_empty"); return
        self._scan_list.clear(); self._page_url = ""     # no page to send as Referer
        for pos, (u, t) in enumerate(links, 1):
            name = t or u.split("?")[0].rstrip("/").rsplit("/", 1)[-1][:60] or u[:60]
            self._scan_list.add(u, host_of(u) or "?", name, named=bool(t), pos=pos)
        self._set_scan_info("list_loaded", n=len(links))
        self._log(f"List loaded: {os.path.basename(p)} ({len(links)} links)", "info")

    def _download_selected(self):
        sel = self._scan_list.selected()
        if not sel:
            self._set_scan_info("nothing_ticked"); return
        if self._running:
            self._set_status("warn", "busy"); return
        self._running = True; self._batch = (1, len(sel))
        self._set_busy(True)
        self._dl_sel_btn.config(text="⏳   " + self.t("downloading_n", n=len(sel)))
        self._prog.set(0); self._set_status("busy", "st_starting")
        threading.Thread(target=self._sel_worker,
                         args=(sel, self._dl_dir, self._page_url), daemon=True).start()

    @stays_awake
    def _sel_worker(self, sel, out_dir, referer):
        ok = fail = 0; reasons = []
        self._open_dir = ""
        referer = referer_for(referer)          # no query string / tracking ids
        for n, it in enumerate(sel, 1):
            def start(t=it["title"], i=n, N=len(sel)):
                self._batch = (i, N); self._prog.set(0)
                self._log(f"[{i}/{N}]  {t}", "info")
                self._set_status("busy", "st_batch", i=i, n=N, pct=0)
            self.after(0, start)
            ref = referer_for(it.get("referer") or referer)     # a lesson's own page, when known
            item_dir = out_dir
            if it.get("folder"):            # a course goes into its own folder (made when first needed)
                item_dir = os.path.join(out_dir, it["folder"])
                try: os.makedirs(item_dir, exist_ok=True)
                except OSError: item_dir = out_dir
                if item_dir != out_dir and not self._open_dir:      # the course folder (not a part's sub-folder)
                    self._open_dir = os.path.join(out_dir, it["folder"].split(os.sep)[0])
            base = self._base_opts(item_dir, ref or None)
            base["progress_hooks"] = [self._hook]
            if it.get("named"):         # title from a link list: keep the course order
                safe = safe_name(it["title"], 80) or "video"
                # number = place in the file (unticking doesn't shift it); a title
                # that already starts with its own number ("03 Installing...") keeps it
                if not re.match(r"\d+\b", safe):
                    safe = f"{it.get('pos', n):02d} - {safe}"
                base["outtmpl"] = os.path.join(item_dir, f"{safe}.%(ext)s")
            def go(o, u, named=bool(it.get("named"))):
                def run(o2):
                    with yt_dlp.YoutubeDL(o2) as y: y.download([u])
                if named:           # numbered course items: the same name is the same lesson, so a finished one is skipped
                    run(o)
                else:               # everything else: a taken name gets "(1)", "(2)" instead of being overwritten
                    run_into_free_names(o, run)
                return True
            target, title = self._resolve_player(it["url"], ref)
            if title and not it.get("named"):
                base["outtmpl"] = os.path.join(item_dir, safe_name(title) + ".%(ext)s")
            try:
                self._attempt(go, base, target, note=False); ok += 1
            except Exception as e:
                fail += 1
                key, tag, action = self._diagnose(str(e)); reasons.append((key, tag, action))
                self.after(0, lambda mm=T["en"][key], raw=clean(e)[:200], tt=tag:
                           (self._log(f"   ✘  {mm}", tt), self._log(f"      {raw}")))

        def done():
            self._running = False; self._batch = None
            self._set_busy(False)
            if ok:
                self._prog.set(100)
                kind, key, kw = self._batch_note(ok, fail)
                self._set_status(kind, key, action="folder", **kw)
            else:
                self._prog.set(0)
                key, tag, action = reasons[0] if reasons else ("st_none_saved", "err", None)
                self._set_status(tag, key, action=action)
        self.after(0, done)

    @staticmethod
    def _batch_note(ok, fail):
        """The final message of a list download: green only if every video was saved."""
        return ("warn" if fail else "ok"), ("st_done_part" if fail else "st_done_n"), {"ok": ok, "n": ok + fail}

    # ══════════════════════════════════════════════════════════
    #  MAINTENANCE
    # ══════════════════════════════════════════════════════════

    def _startup_report(self, quiet=False):
        good = bool(self._ffmpeg) and TRUSTSTORE_OK
        self._pill.config(text=("✓  " + self.t("ready")) if good
                          else ("⚠  " + self.t("attention")),
                          fg=C["pill_ok"] if good else C["pill_warn"],
                          bg=C["pill_ok_bg"] if good else C["pill_warn_bg"])
        ck = self._cookies_file or self._auto_cookie
        rows = [(self.t("sys_ssl"), self.t("sys_ok") if TRUSTSTORE_OK else self.t("sys_missing")),
                (self.t("sys_ffmpeg"), self.t("sys_ok") if self._ffmpeg else self.t("sys_missing")),
                (self.t("sys_cookies"), os.path.basename(ck) if ck else self.t("sys_none")),
                (self.t("sys_engine"), self._engine_ver or yt_dlp.version.__version__),
                (self.t("sys_version"), APP_VER)]
        width = max(len(k) for k, _ in rows) + 3
        self._sys_lbl.config(text="\n".join(f"{k:<{width}}{v}" for k, v in rows))
        if self._ffmpeg:
            self._ffmpeg_btn.pack_forget()
        else:
            self._ffmpeg_btn.pack(side=tk.LEFT, padx=(8, 0), ipadx=10, ipady=4)
        if quiet or self._running:
            return
        if not self._ffmpeg:
            self._set_status("warn", "d_ffmpeg", action="ffmpeg")
        elif self._status_state[0] in ("idle", "warn") and \
                self._status_state[1] in (*self.READY_KEYS.values(), "d_ffmpeg"):
            self._set_status("idle", self._idle_key())

    def _refresh_ffmpeg(self):
        self._ffmpeg = _find_ffmpeg()
        self._startup_report()

    def _install_ffmpeg(self):
        if self._running:
            self._set_status("warn", "busy"); return
        self._running = True
        self._set_status("busy", "st_installing")
        self._log("Installing FFmpeg …", "info")
        def work():
            ok = False
            if sys.platform == "win32" and shutil.which("winget"):
                subprocess.run(["winget", "install", "Gyan.FFmpeg", "--silent",
                                "--accept-package-agreements", "--accept-source-agreements"],
                               capture_output=True, creationflags=NO_WINDOW)
                ok = bool(shutil.which("ffmpeg"))
            elif sys.platform == "darwin" and shutil.which("brew"):
                subprocess.run(["brew", "install", "ffmpeg"], capture_output=True)
                ok = bool(shutil.which("ffmpeg"))
            if not ok and _pip("imageio-ffmpeg"): ok = bool(_find_ffmpeg())
            def fin():
                self._running = False
                self._ffmpeg = _find_ffmpeg()
                self._startup_report(quiet=True)
                self._log("✔  FFmpeg ready" if ok else "✘  FFmpeg install failed",
                          "ok" if ok else "err")
                if ok: self._set_status("ok", "st_helper_ready")
                else:  self._set_status("err", "st_helper_failed", action="details")
            self.after(0, fin)
        threading.Thread(target=work, daemon=True).start()

    def _engine_version(self):
        if FROZEN:
            return _zip_engine_version() or yt_dlp.version.__version__
        try:
            r = subprocess.run([sys.executable, "-c",
                                "import yt_dlp;print(yt_dlp.version.__version__)"],
                               capture_output=True, text=True, timeout=15,
                               creationflags=NO_WINDOW)
            return r.stdout.strip()
        except Exception:
            return ""

    def _force_update(self):
        """Pull the newest engine — YouTube fixes land weekly."""
        if self._running:
            self._set_status("warn", "busy"); return
        self._running = True
        self._log("Updating the downloader engine …", "info")
        self._set_status("busy", "st_updating")
        def work():
            if FROZEN:
                ok = _update_engine_zip()
            else:
                ok = _pip("-U", "--force-reinstall", "yt-dlp[default]") or _pip("-U", "yt-dlp")
            ver = self._engine_version()
            def fin():
                self._running = False
                if ok:
                    self._engine_ver = ver or self._engine_ver
                    self._startup_report(quiet=True)
                    self._log(f"✔  Engine updated to {ver} — restart the app, then retry", "ok")
                    self._set_status("ok", "st_updated")
                else:
                    self._log("✘  Update failed", "err")
                    self._set_status("err", "st_update_failed")
            self.after(0, fin)
        threading.Thread(target=work, daemon=True).start()

    def _bg_update(self):
        def run():
            if FROZEN:      # refresh at most twice a day (the file is about 3 MB)
                tried = ENGINE_ZIP + ".tried"
                fresh = os.path.isfile(tried) and time.time() - os.path.getmtime(tried) < 12 * 3600
                if not fresh:
                    try:
                        os.makedirs(ENGINE_DIR, exist_ok=True); open(tried, "w").close()
                    except OSError:
                        pass
                updated = (not fresh) and _update_engine_zip()
            else:
                updated = _pip("-U", "yt-dlp[default]") or _pip("-U", "yt-dlp")
            if updated:
                v = self._engine_version()
                if v:
                    def fin():
                        self._engine_ver = v
                        self._log(f"Engine version {v}", "plain")
                        self._startup_report(quiet=True)
                    self.after(0, fin)
        threading.Thread(target=run, daemon=True).start()


# ══════════════════════════════════════════════════════════════
#  8.  COMMAND-LINE MODES  (all optional — the GUI is the default)
# ══════════════════════════════════════════════════════════════

def _cli_opts(out_dir, insecure=False, cookiefile=None, url=""):
    """Build yt-dlp options outside the GUI, using the same rules the app uses."""
    ff = _find_ffmpeg()
    o = dict(quiet=True, no_warnings=True, socket_timeout=30,
             http_headers={"User-Agent": UA},
             format=FORMAT_MERGE if ff else FORMAT_SINGLE,
             outtmpl=os.path.join(out_dir, "%(title).80s.%(ext)s"))
    if ff:
        o["ffmpeg_location"] = ff
        o["merge_output_format"] = "mp4"
    if insecure:
        o["nocheckcertificate"] = True
    elif TRUSTSTORE_OK:
        o["compat_opts"] = {"no-certifi"}
    if cookiefile and os.path.isfile(cookiefile):
        o["cookiefile"] = widen_vk_cookies(cookiefile) if is_vk(url) else cookiefile
    return o


def _cli_attempt(url, out_dir, insecure=False, download=True, verbose=True):
    """
    Headless version of the GUI's strategy chain: walk
    (url variant x cookie source x player client) until something works.
    """
    files = discover_cookies()
    sources = [(f"cookies[{os.path.basename(p)}]", p) for p, _, _ in files]
    sources.append(("no cookies", None))
    if is_youtube(url):                      # cookie-free first for YouTube
        sources = [s for s in sources if s[1] is None] + \
                  [s for s in sources if s[1] is not None]

    clients = YT_CLIENT_SETS if is_youtube(url) else [None]
    variants = url_variants(url)
    last = None

    for u in variants:
        for sname, cpath in sources:
            for cs in clients:
                o = _cli_opts(out_dir, insecure, cpath, u)
                if cs:
                    o["extractor_args"] = {"youtube": {"player_client": list(cs)}}
                try:
                    def _run(o2, u=u):
                        with yt_dlp.YoutubeDL(o2) as y:
                            return y.extract_info(u, download=download)
                    info = run_into_free_names(o, _run) if download else _run(o)
                    label = sname + (f" + {'/'.join(cs)}" if cs else "")
                    if u != url:
                        label += f" [via {host_of(u)}]"
                    if verbose:
                        print(f"    ok via {label}")
                    return info, label
                except Exception as e:
                    last = e
                    msg = clean(e).lower()
                    if any(k in msg for k in App.SOFT):
                        continue
                    break
    raise last if last else RuntimeError("no strategy worked")


def run_selftest():
    """Diagnose the machine, then try a real download."""
    line = "=" * 70
    print(f"\n{line}\n  {APP_NAME} {APP_VER} — self test\n{line}\n")

    print("  Environment")
    print(f"    python      {sys.version.split()[0]}")
    print(f"    yt-dlp      {yt_dlp.version.__version__}")
    print(f"    truststore  {'active' if TRUSTSTORE_OK else 'MISSING - run: pip install truststore'}")
    ff = _find_ffmpeg()
    print(f"    ffmpeg      {os.path.basename(ff) if ff else 'MISSING - quality will be capped'}")
    if sys.platform == "win32":
        print("    browsers    Chrome/Edge cookies unreadable (App-Bound Encryption);"
              " export cookies.txt instead")
    print(f"    firefox     {'profile found' if firefox_available() else 'not installed'}")

    print("\n  Cookie files")
    files = discover_cookies()
    if not files:
        print("    none found in Downloads / Desktop / OneDrive / app folder")
    for p, mt, doms in files:
        age = (time.time() - mt) / 3600
        key = [d for d in doms if any(k in d for k in
               ("youtube", "vk.", "vkvideo", "vimeo", "facebook", "instagram"))]
        print(f"    {os.path.basename(p)[:30]:<30} {len(doms):>3} sites  {age:>5.1f}h old")
        if key:
            print(f"      relevant: {', '.join(sorted(key)[:8])}")
        vk_sess = [d for d in ("vk.com", "vk.ru", "vkvideo.ru") if d in doms]
        if vk_sess:
            widened = widen_vk_cookies(p)
            note = "session copied across VK domains" if widened != p \
                   else "VK session already on every VK domain (or absent)"
            print(f"      VK: {note}")
            if widened != p:
                try: os.unlink(widened)
                except Exception: pass

    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "selftest_downloads")
    os.makedirs(out, exist_ok=True)
    print(f"\n  Test download  ->  {out}")
    test_url = "https://www.youtube.com/watch?v=aqz-KE-bpKQ"   # Big Buck Bunny, public
    try:
        info, how = _cli_attempt(test_url, out, download=True)
        print(f"    PASS  {info.get('title','?')[:50]}")
    except Exception as e:
        print(f"    FAIL  {clean(e)[:100]}")

    print(f"\n{line}\n  Done. Run without --selftest to open the window.\n{line}\n")


def make_shortcut():
    """Put a Desktop shortcut on the user's machine so they never see a terminal."""
    script = os.path.abspath(__file__)
    desk = os.path.join(HOME, "Desktop")
    if not os.path.isdir(desk):
        desk = os.path.join(HOME, "OneDrive", "Desktop")
    if not os.path.isdir(desk):
        print(f"Could not find a Desktop folder under {HOME}"); return

    if sys.platform == "win32":
        pyw = sys.executable.replace("python.exe", "pythonw.exe")
        if not os.path.isfile(pyw):
            pyw = sys.executable
        target = os.path.join(desk, f"{APP_NAME}.bat")
        with open(target, "w", encoding="utf-8") as f:
            f.write(f'@echo off\nstart "" "{pyw}" "{script}"\n')
    elif sys.platform == "darwin":
        target = os.path.join(desk, f"{APP_NAME}.command")
        with open(target, "w", encoding="utf-8") as f:
            f.write(f'#!/bin/bash\n"{sys.executable}" "{script}"\n')
        os.chmod(target, 0o755)
    else:
        target = os.path.join(desk, f"{APP_NAME}.desktop")
        with open(target, "w", encoding="utf-8") as f:
            f.write("[Desktop Entry]\nType=Application\n"
                    f"Name={APP_NAME}\n"
                    f"Exec={sys.executable} \"{script}\"\n"
                    "Terminal=false\n")
        os.chmod(target, 0o755)
    print(f"Shortcut created:\n  {target}")


def run_headless(url, out_dir, insecure=False):
    os.makedirs(out_dir, exist_ok=True)
    print(f"Downloading: {url}")
    try:
        info, how = _cli_attempt(url, out_dir, insecure, download=True)
        print(f"Saved '{info.get('title','?')}' to {out_dir}")
        return 0
    except Exception as e:
        print(f"Failed: {clean(e)[:200]}")
        return 1


def main():
    ap = argparse.ArgumentParser(
        prog="VideoDownloader",
        description=f"{APP_NAME} {APP_VER} — download videos at 480p")
    ap.add_argument("--selftest", action="store_true",
                    help="check the setup and try a test download")
    ap.add_argument("--shortcut", action="store_true",
                    help="create a Desktop shortcut and exit")
    ap.add_argument("--url", default="", help="download one link without opening the window")
    ap.add_argument("--dir", default=os.path.join(HOME, "Downloads"),
                    help="where to save (default: Downloads)")
    ap.add_argument("--insecure", action="store_true",
                    help="skip certificate verification (last resort)")
    args, _unknown = ap.parse_known_args()

    if args.shortcut:
        make_shortcut(); return 0
    if args.selftest:
        run_selftest(); return 0
    if args.url:
        return run_headless(args.url, args.dir, args.insecure)

    App().mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
