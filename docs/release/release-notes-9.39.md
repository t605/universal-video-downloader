# Universal Video Downloader 9.39 - VK live links, unfinished recordings are kept, a new icon

Changes since 9.33, the previous release.

**New:**

- **"Record a webinar" accepts VK video and VK Video Live links** (`vkvideo.ru/live-...` or `/video-...`). Press "Start recording" before the broadcast: the program waits for it and records it. The first page no longer downloads a running broadcast without progress or a Stop button; it points to "Record a webinar".
- **A new program icon** (a video camera with a green arrow) on the taskbar, the window, the shortcuts and the Setup, so the program can be told apart from others. The panda logo stays inside the window.
- **Low screens** (for example 1366 x 768): a page that does not fit can now be scrolled.

**Fixed:**

- **An interrupted recording is no longer deleted.** A large unfinished file is kept, with "(unfinished)" in its name.
- **A live school webinar whose stream stands still.** The program now picks a stream that is moving, switches when it stops, also saves earlier pieces that are still on the server, and warns when the result is very short instead of reporting success.
- **A school webinar that plays a ready video on a schedule, in a Kinescope player.** It is now saved from its first minute, with sound.
- **A wrong message about YouTube** for a VK broadcast that had not started yet.
- **A VK webinar that did not start because of an old login file.** The program tries again without the file.
- **A recording that joins late no longer stops after catching up.** A long download of the earlier part is not counted as silence of the broadcast.
- **Security: a specially made web address can no longer receive your saved login.** The program now reads the site name of an address the same way the network library does; an address that hides another site gets no cookies.

**To upgrade:** close the program, then run the new Setup file (Windows may ask: "More info", then "Run anyway"; the file is not signed). Saved logins stay. Windows may show the old picture on a shortcut for a while.

**Known limits:**

- If you start a VK recording after the broadcast has begun, the program waits (up to 4 hours) for VK's full recording.
- The other limits of 9.33 still apply.
- The repository now also holds a Linux launcher and package script. They are a trial: the launcher was run on one Linux Mint laptop with version 9.37, the `.deb` package has not been tried on Linux Mint, and no Linux file is attached to this release.

*Built with Claude Code: the rules and decisions are the owner's, the program code was written with Claude Code.*

## Files

| File | Size | SHA-256 |
|---|---|---|
| UniversalVideoDownloader-Setup.exe (recommended) | 52.2 MB | `08CC0416E8C827686F23BE6C642EDF858B892316EEC256AE347E957F9E6037CF` |
| UniversalVideoDownloader.zip (alternative: a `.bat` launcher) | 0.1 MB | `3CC48B8B83ECAF920238C59670376D595E1C5741EBE1AADCC8613BC249C7C265` |

## Tested

- 354 automated offline tests pass on the computer that built these files.
- GitHub Actions, on the same source code: the tests on Windows and Linux; the Setup built, installed, started and removed on Windows; the `.deb` built, installed, started and removed on Ubuntu. It builds its own copies, not the files below.
- An earlier 9.39 build (without the two late fixes) was installed, showed the new icon and saved a small local test clip with picture and sound.
- A VK link was used in "Record a webinar" on a real broadcast (version 9.38): the result was a 1 h 49 min file with picture and sound.
- **Not tested:** the files below have not been installed; the fixes for a standing-still stream and for a late join on a real webinar; the `.deb` on Linux Mint; Windows 10, screen scaling above 100 %, a screen reader.
