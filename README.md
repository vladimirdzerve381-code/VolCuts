# VolCuts

[English](README.md) · [Русский](README.ru.md)

A Windows app that automatically cuts vertical clips (9:16, for TikTok / Shorts / Reels) from Twitch streams: from recordings (VODs) and live, while the stream is on.

You post the clips yourself. The app only cuts them.

The interface is available in **English and Russian**. Switch with the **RU / EN** link at the bottom of the left menu (the app restarts). By default it follows your Windows language.

## Features

- **Live**: watches the stream and cuts a clip when chat and sound “explode”.
- **Stream recording**: takes a VOD link and finds the brightest moments.
- **Minute cuts**: splits a long video into one-minute pieces in phone format.
- **Subtitles** for any video, with word highlighting and meme pictures instead of swear words.
- Detects **the streamer's laughter by sound** and counts **clips that viewers made** on Twitch.
- **Layouts**: game on top and the cam below, or the streamer large. You can teach the app a scene with one button.
- Inserts (memes), bottom “fillers” (a ball bouncing through rings), a job queue, a clip viewer.
- **Chat analysis**: shows which words in a particular streamer's chat are shouted at good moments, and learns them.

Everything is configured inside the app. Each tab has an **Advanced settings** button with the options for that tab.

## Install

1. Install [Python](https://www.python.org/downloads/) (3.10 or newer). Tick **Add Python to PATH** in the installer.
2. Install [ffmpeg](https://ffmpeg.org/): in a terminal run `winget install Gyan.FFmpeg`.
3. Download this repository (green **Code → Download ZIP**) and unpack it.
4. Run `INSTALL.bat` (installs the libraries, once). With an NVIDIA GPU you can also run `INSTALL_GPU.bat` for faster subtitles.
5. Run `START.bat`. The app window opens.

On first run the app downloads what it needs (the speech model, TwitchDownloaderCLI for chat).

## Usage

Open **Live** (enter a channel and start) or **Stream recording** (paste a VOD link). Finished clips are in the `clips` folder. If a layout was detected wrongly, use “Remember scene” on the **Clips** tab.

For subtitles, set **Speech language in the video** (Advanced settings on the Subtitles tab): Russian, English, Ukrainian or Auto.

## Good to know

- The app uses unofficial ways to get Twitch data (stream recording, chat, viewer clips). If Twitch changes something, some features may stop working.
- Clips of other people's streams belong to their authors. Make sure the streamer is fine with it before posting.
- Not affiliated with or endorsed by Twitch. Twitch is a trademark of its owner.
- The project is made with AI help and comes “as is”. Bugs are possible, Issues are welcome.
- Third-party tools with their own licenses are used: ffmpeg, yt-dlp, streamlink, faster-whisper, OpenCV, TwitchDownloaderCLI, chat-downloader.
- The built-in swear-word filter for subtitle censorship currently covers Russian only.

## Support the project

If the app saved you time, you can support the author:

**[DonationAlerts](https://www.donationalerts.com/r/YOUR_NICK)**

## License

[MIT](LICENSE): do whatever you want with the code.
