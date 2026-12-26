"""Writes the Linux Mint installer (.deb) and the tar.gz for Google Drive; works on Windows.

Usage: python installer/build_deb.py <output folder>
"""
import io
import os
import re
import sys
import tarfile
import time

from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROGRAM_FILES = ("VideoDownloader.sh", "VideoDownloader.py", "README_LINUX.txt", "LICENSE")

CONTROL = """Package: universalvideodownloader
Version: {version}
Section: video
Priority: optional
Architecture: all
Depends: python3 (>= 3.10), python3-tk, python3-venv, ffmpeg
Maintainer: Michael Yeruhimovich
Description: Universal Video Downloader
 Downloads videos and records webinars.
 The download libraries are fetched on the first start. Built with Claude Code.
"""

# an entry made by an earlier run from an unpacked folder would hide the installed one
POSTINST = """#!/bin/sh
rm -f /home/*/.local/share/applications/universal-video-downloader.desktop
exit 0
"""

START = """#!/bin/sh
exec bash /opt/universalvideodownloader/VideoDownloader.sh "$@"
"""

DESKTOP = """[Desktop Entry]
Type=Application
Name=Universal Video Downloader
Exec=universalvideodownloader
Icon=universalvideodownloader
Terminal=false
Categories=AudioVideo;Network;
"""


def read(name):
    with open(os.path.join(ROOT, name), "rb") as f:
        return f.read()


def version():
    return re.search(rb'(?m)^APP_VER\s*=\s*"([^"]+)"', read("VideoDownloader.py")).group(1).decode()


def add(tar, name, data, mode, kind=tarfile.REGTYPE):
    info = tarfile.TarInfo(name)
    info.type, info.mode, info.size, info.mtime = kind, mode, len(data), int(time.time())
    info.uname = info.gname = "root"
    tar.addfile(info, io.BytesIO(data))


def tar_gz(files):
    """files: (path inside the archive, content, mode). Folders are added, all owned by root."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz", format=tarfile.GNU_FORMAT) as tar:
        made = set()
        for path, data, mode in files:
            parts = path.split("/")[:-1]
            for depth in range(len(parts) + 1):
                folder = "/".join(["."] + parts[:depth]) + "/"
                if folder not in made:
                    made.add(folder)
                    add(tar, folder, b"", 0o755, tarfile.DIRTYPE)
            add(tar, "./" + path, data, mode)
    return out.getvalue()


def ar(members):
    out = b"!<arch>\n"
    for name, data in members:
        header = f"{name:<16}{int(time.time()):<12}{0:<6}{0:<6}{'100644':<8}{len(data):<10}`\n"
        out += header.encode("ascii") + data + (b"\n" if len(data) % 2 else b"")
    return out


def mode_of(name):
    return 0o755 if name.endswith(".sh") else 0o644


def build(dest):
    ver = version()
    files = [(f"opt/universalvideodownloader/{n}", read(n), mode_of(n)) for n in PROGRAM_FILES]
    icon = io.BytesIO()
    with Image.open(os.path.join(ROOT, "installer", "app.ico")) as image:
        image.convert("RGBA").resize((256, 256), Image.Resampling.LANCZOS).save(icon, "PNG")
    files += [
        ("usr/bin/universalvideodownloader", START.encode(), 0o755),
        ("usr/share/applications/universal-video-downloader.desktop", DESKTOP.encode(), 0o644),
        ("usr/share/icons/hicolor/256x256/apps/universalvideodownloader.png", icon.getvalue(), 0o644),
    ]
    os.makedirs(dest, exist_ok=True)
    deb = os.path.join(dest, "UniversalVideoDownloader-Setup.deb")
    with open(deb, "wb") as f:
        f.write(ar([
            ("debian-binary", b"2.0\n"),
            ("control.tar.gz", tar_gz([("control", CONTROL.format(version=ver).encode(), 0o644),
                                       ("postinst", POSTINST.encode(), 0o755)])),
            ("data.tar.gz", tar_gz(files)),
        ]))
    top = f"UniversalVideoDownloader-Linux-{ver}"
    target = os.path.join(dest, top + ".tar.gz")
    with tarfile.open(target, "w:gz") as tar:
        with open(deb, "rb") as f:
            add(tar, f"{top}/{os.path.basename(deb)}", f.read(), 0o644)
        for n in PROGRAM_FILES:
            add(tar, f"{top}/{n}", read(n), mode_of(n))
    return deb, target


if __name__ == "__main__":
    for path in build(sys.argv[1]):
        print(f"Linux file built: {path}")
