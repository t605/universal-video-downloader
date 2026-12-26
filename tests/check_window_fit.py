"""Window-fit check (needs a screen; NOT part of the build tests): does every page fit inside the window?

Run it after ANY change to the layout or to a text, and before a release:
    python tests\\check_window_fit.py
For both languages and for the default AND the minimum window size it shows each page and compares the height the
page needs with the height the window gives it. Exit code 0 = nothing is clipped, 1 = at least one page is clipped.
It starts the real window briefly, uses a scratch data folder and never touches the network or the clipboard.
(Added 2026-11-20 after a button on the Russian room page was cut off at the old default size.)
"""
import os
import runpy
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SPARE_MIN = 8   # pixels of free space we want to keep, so another font rendering cannot clip a page

sys.argv = ["x"]
os.environ["LOCALAPPDATA"] = os.path.join(tempfile.gettempdir(), "uvd_fit_check")
os.makedirs(os.environ["LOCALAPPDATA"], exist_ok=True)
mod = runpy.run_path(os.path.join(os.path.dirname(HERE), "VideoDownloader.py"), run_name="fitcheck")
mod["COOKIE_DIRS"][:] = []
app = mod["App"]()
app._read_clip = lambda: ""
app.update()
bad = 0
default_geo = f"{app.winfo_width()}x{app.winfo_height()}"
print(f"default window {default_geo}, minimum {app.minsize()[0]}x{app.minsize()[1]}")
for size in ("default", "min"):
    for lang in ("en", "ru"):
        if app._lang != lang:
            app._switch_lang()
            app.update()
            app._read_clip = lambda: ""
        if size == "default":
            app.geometry(default_geo)
        else:
            mw, mh = app.minsize()
            app.geometry(f"{mw}x{mh}")
        app.update()
        for page in ("main", "scan", "room", "cookies", "details"):
            app._show(page)
            app.update()
            app.update_idletasks()
            p = app._pages[page]
            spare = app._view.winfo_height() - p.winfo_reqheight()
            lowest = max(c.winfo_y() + c.winfo_height() for c in p.winfo_children())
            ok = spare >= SPARE_MIN and lowest <= app._view.winfo_height()
            if not ok:
                bad += 1
            print(f"{size:7} {lang} {page:8} {app.winfo_width()}x{app.winfo_height()}  spare {spare:4} px  {'ok' if ok else 'CLIPPED'}")
# The longest status messages of the room recorder must not push the page out of its space (added 2026-11-20).
STATUS_KEYS = [("busy", "st_room_wait_full", dict(h=4, w="3:59:59", r="3:59:59")), ("busy", "st_room_getting_full", dict(t="2:28:34")),
               ("busy", "st_room_checking", {}), ("busy", "st_room_rec_vod", dict(t="2:28:34", total="2:43:39")), ("busy", "st_room_rec_late", dict(t="2:28:34")),
               ("warn", "st_room_done_late", dict(t="2:28:34")), ("warn", "st_room_done_late_nofull", dict(t="2:28:34")),
               ("warn", "st_room_done_skipped", dict(n=12)), ("warn", "st_room_done_check", dict(t="2:28:34")),
               ("err", "room_err_gc_nostream", {}), ("err", "room_err_enc", {}),
               ("warn", "st_room_done_late_gaps", dict(t="2:28:34")), ("warn", "st_room_done_noaudio", {}),
               ("err", "room_err_audio", {}), ("err", "room_err_sound", {}), ("busy", "st_room_rec_sound", {}), ("warn", "st_done_part", dict(ok=11, n=13)), ("warn", "d_no_player", {}), ("warn", "st_room_net_wait", {}), ("err", "d_disk", {}), ("warn", "st_room_done_cut", dict(t="2:28:34", total="2:43:39")), ("warn", "st_room_done_stopped", dict(t="2:28:34")), ("warn", "st_room_silent", {}), ("busy", "st_room_rec_earlier", dict(t="2:28:34", e="1:02:58")), ("ok", "st_room_done_earlier", dict(t="2:28:34")), ("warn", "st_room_done_short", dict(t="0:00:06"))]
for lang in ("ru", "en"):
    if app._lang != lang:
        app._switch_lang()
        app.update()
        app._read_clip = lambda: ""
    mw, mh = app.minsize()
    app.geometry(f"{mw}x{mh}")
    app._show("room")
    for kind, key, kw in STATUS_KEYS:
        app._set_status(kind, key, action="convfolder", **kw)
        app.update()
        app.update_idletasks()
        p = app._pages["room"]
        spare = app._view.winfo_height() - p.winfo_reqheight()
        ok = spare >= SPARE_MIN
        if not ok:
            bad += 1
        print(f"status  {lang} {key:26} {app.winfo_width()}x{app.winfo_height()}  spare {spare:4} px  {'ok' if ok else 'CLIPPED'}")
    # The texts that send the user to "Record a webinar", on the pages where they appear (added 2026-12-01).
    for page, key in (("main", "d_webinar"), ("scan", "scan_webinar"), ("room", "enter_not_needed")):
        app._show(page)
        if page == "main":
            app._set_status("warn", key, action="room")
            app._url_state = ("fail", key, "warn")
            app._render_url_info()
        elif page == "scan":
            app._set_scan_info(key)
        else:
            app._set_status("ok", key)
        app.update()
        app.update_idletasks()
        spare = app._view.winfo_height() - app._pages[page].winfo_reqheight()
        ok = spare >= SPARE_MIN
        if not ok:
            bad += 1
        print(f"9.33    {lang} {key:26} {app.winfo_width()}x{app.winfo_height()}  spare {spare:4} px  {'ok' if ok else 'CLIPPED'}")
    app._url_state = None
    app._render_url_info()

# A small laptop screen (1366x768, added 2026-12-23): the window gets about 678 px. A page may be taller than the
# space, but then it must scroll, and its bottom must come into view at the end of the scroll.
for lang in ("ru", "en"):
    if app._lang != lang:
        app._switch_lang()
        app.update()
        app._read_clip = lambda: ""
    app.minsize(1000, 600)
    app.geometry("1000x678")
    for page in ("main", "scan", "room", "cookies", "details"):
        app._show(page)
        app.update()
        until = time.time() + 0.7          # the page area looks at its height a few times a second
        while time.time() < until:
            app.update()
            time.sleep(0.02)
        p = app._pages[page]
        view = app._view
        canvas = app._canvas
        canvas.yview_moveto(1.0)
        app.update()
        hidden = p.winfo_rooty() + p.winfo_reqheight() - (view.winfo_rooty() + view.winfo_height())
        ok = hidden <= 1
        if not ok:
            bad += 1
        print(f"small   {lang} {page:8} {app.winfo_width()}x{app.winfo_height()}  hidden {max(0, hidden):4} px  {'ok' if ok else 'CLIPPED'}")
        canvas.yview_moveto(0.0)
app.destroy()
print("pages clipped:", bad)
sys.exit(1 if bad else 0)
