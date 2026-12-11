# Universal Video Downloader 9.33 - two more kinds of webinar, and a clearer way to record them

**Fixed:**

- **A webinar room that plays a video from the room's own storage** ("disk"). The program said "This room plays its video from a source the program cannot record yet". It now saves the whole video, with sound. Press "Start recording" while the webinar is running: after the end the room no longer shows the video.
- **A school webinar page whose live broadcast is shown by a Kinescope player.** The program waited for the broadcast for ever, because it asked another video service. It now waits for the Kinescope broadcast and saves the picture and the sound at the same time, then joins them into one MP4. The sound keeps its own time stamps, so it stays in step with the picture. **Not yet tried on a real running broadcast.**
- A webinar link pasted on the main screen (or on "Several videos") was treated as an ordinary video. When the page shows a broadcast or a scheduled recording, the program now says "This is a webinar page", and on the main screen a button "Record a webinar" opens the right page with the link in it.
- The "name and e-mail" window said "This page shows no entry form" and advised a login file on a page that shows its webinar without any entry. It now sends nothing, closes, opens "Record a webinar" with the link and says that no entry is needed.

**To upgrade:** close the program, then run the new Setup file (Windows may ask: "More info", then "Run anyway"; the file is not signed). Saved logins stay.

**Known limits:**

- A school broadcast of this new kind that is already on air when you press the button is recorded from that moment on.
- In a Bizon365 room, a running Kinescope broadcast that sends its sound separately still cannot be recorded (the program says so).
- A running broadcast cannot wait for a lost connection.
- After a live webinar has ended, its page may still look like a webinar page: "Record a webinar" then waits and nothing comes. If the school put the recording into a lesson, paste the lesson's link on the main screen.
- A piece the video server refuses is skipped (the message says the video is not complete).
- Keyboard focus is hard to see on the blue buttons; Windows scaling of 125-150 % on a 1080p screen may hide the bottom of the window.

*Built with Claude Code: the rules and decisions are the owner's, the program code was written with Claude Code.*

## Files

| File | Size | SHA-256 |
|---|---|---|
| UniversalVideoDownloader-Setup.exe (recommended) | 51.7 MB | `1A5CAF9184A1260C04EDEC2EE7337B6CBA2E95EC5E17917198F6C65C3E3E2DCD` |
| UniversalVideoDownloader.zip (alternative: a `.bat` launcher) | 0.1 MB | `95C209D3881E03A798840CB32AFBD5A5EC20F8B8F8BD5A52E42DD4EC8F6DB541` |

## Tested

- 299 automated offline tests pass (134 room, 25 audio and file names, 22 login, 8 scan, 7 engine, 23 texts, 80 webinar pages).
- The way from a pasted webinar link and from the "name and e-mail" window to "Record a webinar" was tried in the real window, in both languages, against a made-up school only.
- Room storage video: on one real room, in a browser, the player's address, the list of pieces (5 h 19 min, no copy protection) and three pieces (each with picture and sound) were checked. The program's own code was tried with made-up servers only.
- School broadcast with a Kinescope player: on one real page the program recognised the player and waited quietly while nothing was on air. Recording was tried with made-up broadcasts only.
- **Not tested:** a whole recording of either new kind on a real website; a real internet break; the new window on a screen with scaling above 100 %, on a clean PC, on Windows 10, with a screen reader, and by the people it is made for.
- The window layout was measured again: nothing is clipped at the default and the smallest window size.
