# Universal Video Downloader 9.36 - webinars that were never recorded, and a wrong message

**Fixed:**

- **A school webinar that plays a ready video on a schedule, in a Kinescope player.** "Record a webinar" waited for ever although the webinar had begun: the school answered at once, but the program only recognised the school's older video player. It now saves the whole video from its first minute, with sound.

- **A wrong message about YouTube.** For a VK broadcast that had not started yet the program said "YouTube wants proof you are a person". It now says that the website gives no video yet.

- **A VK webinar that did not start recording because of an old login file.** VK refused a saved login ("only for registered users") although the broadcast was open to everyone. The program now tries again without the file.

**To upgrade:** close the program, then run the new Setup file (Windows may ask: "More info", then "Run anyway"; the file is not signed). Saved logins stay.

**Known limits:**

- While a running VK broadcast is downloaded from the main screen, the window shows only "Downloading..." without minutes or a Stop button, although it is recording.
- The other limits of 9.33 still apply.

*Built with Claude Code: the rules and decisions are the owner's, the program code was written with Claude Code.*

## Files

| File | Size | SHA-256 |
|---|---|---|
| UniversalVideoDownloader-Setup.exe (recommended) | 52.2 MB | `04B444BF964B2181D570CEFB4A47025C737141B108E9B7ACCEF788C04FEAF40B` |
| UniversalVideoDownloader.zip (alternative: a `.bat` launcher) | 0.1 MB | `8BF16DB3F83373612E61C30878679A7906CCD77AABB454097EC827A95EFF23F4` |

## Tested

- 307 automated offline tests pass, eight of them new for these three fixes. The old login file fix was checked by these tests only.
- The webinar fix was run on the real webinar that had failed, from the pasted link to the finished MP4.
- 9.36 was also used through the program window on two real webinars of other kinds (not the cases fixed above): a webinar room with VK video, saved as a 3 h 22 min file, and a finished school webinar in a Kinescope player, saved as a 1 h 19 min file. Both files have picture and sound.
- **Not tested:** the webinar fix through the program window on a real webinar; other schools of this kind; a clean PC, Windows 10, screen scaling above 100 %, a screen reader.
