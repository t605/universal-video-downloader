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

**To upgrade:** close the program, then run the new Setup file (Windows may ask: "More info", then "Run anyway"; the file is not signed). Saved logins stay. Windows may show the old picture on a shortcut for a while.

**Known limits:**

- If you start a VK recording after the broadcast has begun, the program waits (up to 4 hours) for VK's full recording.
- The other limits of 9.33 still apply.
- The repository now also holds a Linux launcher and package script. They are a trial: the launcher was run on one Linux Mint laptop with version 9.37, the `.deb` package has not been tested, and no Linux file is attached to this release.

*Built with Claude Code: the rules and decisions are the owner's, the program code was written with Claude Code.*

## Files

| File | Size | SHA-256 |
|---|---|---|
| UniversalVideoDownloader-Setup.exe (recommended) | 52.2 MB | `1A86A1A9D1AA88E8AEC1935DACFF5FC57D98347B2973F259B63CCB81C2D808F0` |
| UniversalVideoDownloader.zip (alternative: a `.bat` launcher) | 0.1 MB | `ECC76C5F9AE0DA1A340D1DA5192F5E6252A7615FBC4B31AEE4614F8BEC2504E3` |

## Tested

- 352 automated offline tests pass.
- The installed 9.39 showed the new icon, opened its window and saved a small local test clip with picture and sound.
- A VK link was used in "Record a webinar" on a real broadcast (version 9.38): the result was a 1 h 49 min file with picture and sound.
- **Not tested:** the fix for a standing-still stream on a real webinar; the `.deb` package; a clean PC, Windows 10, screen scaling above 100 %, a screen reader.
