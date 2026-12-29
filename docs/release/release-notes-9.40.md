# Universal Video Downloader 9.40 - the same fixes as the current 9.39 files, under a new version number

The 9.39 files published on 26.12 already contain these two fixes. An earlier build that was also called 9.39 did not, so the number was raised to tell them apart.

**Fixed (compared with that earlier 9.39 build):**

- **A recording that joins late no longer stops after catching up.**
- **Security: a specially made web address can no longer receive your saved login.**

**To upgrade:** close the program, then run the new Setup file. Saved logins stay.

*Built with Claude Code: the rules and decisions are the owner's, the program code was written with Claude Code.*

## Files

| File | Size | SHA-256 |
|---|---|---|
| UniversalVideoDownloader-Setup.exe (recommended) | 52.2 MB | `4B301214680F3CA7FBBF3934E8820ECC13975413B1E7913F479AD06A7FC7BA39` |
| UniversalVideoDownloader.zip (alternative: a `.bat` launcher) | 0.1 MB | `7CA9BAE93DF3B770FF01F68999790DF2F415AFA976140859CD113256746BEB20` |

## Tested

- 354 automated offline tests pass; every page fits in the window.
- **Not tested:** these files have not been installed or run; the late-join fix on a real webinar; the Linux packages on Linux Mint.
