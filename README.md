# Video Downloader (Android + iOS)

Paste a link from YouTube, Instagram, TikTok, Facebook, X/Twitter, Vimeo and
[~1,800 other sites](https://github.com/yt-dlp/yt-dlp/blob/master/supportedsites.md),
see the preview, pick a quality, and it saves to the phone's gallery.
Photos work too: Instagram/X/Pinterest photo posts and carousels, direct image
links, and the videos and images on any ordinary web page.

```
video-downloader/
├── app/      React Native (Expo) app: one codebase for Android and iOS
└── server/   Python FastAPI + yt-dlp + ffmpeg: turns links into video files
```

## How it works

1. The app sends the link to the **server** (`POST /api/resolve`). yt-dlp reads
   the page and returns the title, thumbnail and qualities (1080p, 720p, audio…).
2. When you tap **Download**, the server downloads that quality, joins the video
   and audio tracks with ffmpeg (YouTube sends them separately above 360p), and
   prefers H.264/AAC MP4 so the file plays in every phone gallery.
3. The app downloads the finished file and saves it to the phone's **Gallery**
   (on iPhone also in a "Video Downloader" album). Audio-only goes to Music on Android, and to the share
   sheet (Files, WhatsApp…) on iOS.

**Photos and any website.** If yt-dlp finds no video, the server tries, in order:
[gallery-dl](https://github.com/mikf/gallery-dl) (photo posts, carousels and
galleries on ~300 sites), then the page itself (a direct image/video link, or the
page's `og:video`, `<video>`, `og:image`, `twitter:image` and large `<img>` tags,
up to 60 items). The answer then has one option `media` plus a `media` list; the
app shows a grid where you pick items, and the job (`{"option":"media","pick":[0,2]}`)
returns several files: `GET /api/jobs/{id}/file?i=N`. Previews come through
`/api/thumb` (small JPEGs; many sites block images loaded by other apps).
AVIF/BMP/TIFF and still WebP are saved as JPEG so every gallery can show them.
The iPhone Shortcut (`/api/quick`) saves the first photo when a link has no video.
Instagram/X posts that need a login may only give their main image unless
`YTDLP_COOKIES` points to a cookies.txt (also used by gallery-dl).

Why a server? yt-dlp is Python and can't run inside an iOS app, and the
direct video links sites give out are locked to the IP that asked for them.

## 1. Run the server (Windows, this PC)

```powershell
powershell -ExecutionPolicy Bypass -File server\start-server.ps1
```

This starts the server **and** the Cloudflare Tunnel, so the app works on any
network (mobile data, other Wi-Fi) at **https://ajnsapp.izonemax.com**
(the older address dl.izonemax.com still works for apps installed before the change). The PC must
be switched on and awake: if it's off or asleep, the app can't download.

**Auto-start:** Windows Task Scheduler task **"AJN Video Downloader Server"**
runs `server\start-hidden.vbs` at login and again every 5 minutes.
`start-server.ps1` exits straight away if the server is already up, so the
5-minute run only restarts what has stopped. Everything runs with no window;
logs go to `server\server.log`. The tunnel is run by `server\tunnel-keeper.ps1`,
which checks every 15 s and restarts cloudflared if it isn't running (after a
reboot, a network drop or a crash: the cause of Cloudflare "error 1033"). It
notes each restart in `server\keeper.log`.

* To restart everything: end the server's `python.exe`, the tunnel-keeper
  `powershell.exe` and `cloudflared.exe` in Task Manager, then run
  `Start-ScheduledTask "AJN Video Downloader Server"` (or wait up to 5 minutes).
  Don't start the server from inside the Claude app or another program: Windows
  closes it when that program closes.
* To turn auto-start off: `Unregister-ScheduledTask "AJN Video Downloader Server"`.
* Tunnel: named `video-downloader`. Everything it needs is in `server\tunnel\`:
  `cloudflared.exe`, `config.yml` (ajnsapp.izonemax.com and dl.izonemax.com →
  http://localhost:8000) and the credentials `.json` (secret, gitignored).
  Tunnel log: `server\tunnel.log`.
* API key: `server\api-key.txt` (made on first run). The server refuses requests
  without it. The APK has the key built in (`app/src/server-config.ts`), so anyone
  with your APK can use your server; if it leaks, delete `api-key.txt`, start the
  server again (it makes a new key), copy the new key into `server-config.ts`
  and rebuild the APK.
* On home Wi-Fi the app can also use `http://192.168.0.231:8000` (set it in ⚙︎).
* Check it's up: https://ajnsapp.izonemax.com/api/health should show `"ok":true`.

Optional environment variables (see the top of `server/main.py`):

| Variable | Use |
|---|---|
| `API_KEY` | Overrides the key in `api-key.txt`. |
| `YTDLP_COOKIES` | Path to a `cookies.txt` exported from a logged-in browser. Needed for private/age-restricted posts and often for Instagram & Facebook. |
| `FILE_TTL_MIN` | Minutes to keep finished files (default 60). |
| `MAX_PARALLEL` | Downloads at once (default 3). |

When a site stops working, update yt-dlp first (`start-server.ps1` does it on every start).

## 2. Android app

Name and icon: "Video Downloader by AJN", shown as "AJN Videos" on the home
screen (`app/plugins/withLauncherLabel.js`). The AJN icon is drawn by
`app/assets/make-icons.py` (run `python make-icons.py` in `app/assets` to
regenerate all icon sizes; `ajn-logo.png` is the 1024px master).

**Download link:** https://ajnsapp.izonemax.com/app opens a "Video Downloader by AJN"
page (that name also shows in WhatsApp link previews) with a Download button.
It serves `VideoDownloader.apk` from this folder, so after a rebuild just copy
the new APK here. The link works only while the server is running. Anyone with
the link can install the app and use your server.

**Who downloaded it:** each tap on Download is logged to
`server/downloads-log.jsonl` (time, IP and country from Cloudflare, phone model,
Android/iOS version, browser; gitignored). See it at
`https://ajnsapp.izonemax.com/app/stats?key=<API key from server/api-key.txt>`
(401 without the key). The phone model comes from the browser: Samsung Internet
sends it in the User-Agent, and Chrome sends it as a client hint
(`Sec-CH-UA-Model`, requested by the /app page). Some browsers show only
"Android x". Resumed partial downloads aren't counted twice, but downloading again
is. Phone IDs (IMEI, serial, number) can't be read by any website or app. Delete
the .jsonl file to reset the counts.

**If installing fails:** "problem parsing the package" usually means an old or
incomplete download (download again from the link, file `AJN-Videos.apk`);
"package conflicts" means an older copy is installed (uninstall "Video
Downloader" / "AJN Videos" first). The app needs Android 7 or newer. Package ID
is `com.ajn.videos` since version 1.0.1.

**Ready-made APK:** `VideoDownloader.apk` in this folder (a copy of
`app\android\app\build\outputs\apk\release\app-release.apk`).
Copy it to the phone (WhatsApp to yourself, USB, Google Drive), open it, and
allow "Install unknown apps". Then in the app tap ⚙︎ → set the server URL → **Test**.

Rebuild after changing the code:

```powershell
cd app\android
$env:JAVA_HOME = "C:\Program Files\Microsoft\jdk-17.0.21.103-hotspot"
.\gradlew.bat assembleRelease
```

This release APK is signed with Android's shared test key, which is fine for
sideloading to your own and friends' phones. Before giving it out widely, make
your own signing key (https://reactnative.dev/docs/signed-apk-android) so
updates can't be faked; keep that key safe, since updates must use the same key.

`assembleDebug` makes a *development* APK that loads its code from your PC
(`cd app; npx expo start`), handy while editing but not for sharing.

## 3. iPhone (web app)

iPhones use the web version: open **https://ajnsapp.izonemax.com** in Safari,
tap **Share → Add to Home Screen**. It gets the AJN icon ("AJN Videos") and opens
full-screen like an app. Same flow: paste link → preview → quality → Download,
then **Save video** opens the share sheet → **Save Video** (Photos) or **Save to
Files**. If that fails, "Open the file directly" downloads it in Safari (Files ›
Downloads). Very large videos (several hundred MB) may be too big for Safari's
memory; pick a lower quality for those.

**iPhone-ready videos:** iPhone Photos only accepts H.264 or HEVC video with
AAC audio. Instagram often sends VP9, YouTube 1440p/4K is VP9/AV1, and some
sites use WebM/Opus; without conversion those open only in VLC and **Save Video**
is missing. The web app on an iPhone sends `"ios": true`, and the Shortcut always
does, so the server converts those files to H.264/AAC MP4 (`make_ios_ready` in
`main.py`; progress shows "Converting for iPhone Photos…"). Files that are
already H.264/HEVC are only re-packed (HEVC tagged `hvc1`). It uses the AMD
graphics encoder (`h264_amf`) when it works, otherwise `libx264`. The NVIDIA one
needs a newer driver. A 98 s 1080p reel converts in about 14 s; the file is about
1.4× bigger than the VP9 original. The Android app doesn't ask for this, because
Android galleries play VP9.

### Save straight to Photos (iPhone Shortcut "AJN Save")

Skips the share sheet: Instagram/YouTube/TikTok → Share → **AJN Save** → the video
lands in Photos. It uses the one-step route `GET /api/quick?key=KEY&url=LINK`
(add `&audio=1` for audio), which downloads the best version up to 1080p
(H.264/AAC MP4 when available) and returns the file itself.

One-time setup (the web app shows the same steps under "⚡ Save straight to Photos"):
1. In the web app tap **Copy Shortcut link** (copies `https://ajnsapp.izonemax.com/api/quick?key=…&url=`).
2. Shortcuts app → **+** → name it **AJN Save**.
3. Add **URL Encode**, input = *Shortcut Input*.
4. Add **Get Contents of URL**: paste the copied link, then insert the *URL Encoded Text* variable right after it.
5. Add **Save to Photo Album** (Recents).
6. Shortcut settings (ⓘ): turn on **Show in Share Sheet**, receive **URLs** and **Text**;
   if there's no input → **Get Clipboard**.

Limits: Cloudflare cuts requests at about 100 s (the server gives up at 95 s with
error 504), so this is for short clips/Reels; use the web app for long videos.
Errors (bad link, private video) come back as JSON, and the shortcut then stops at
"Save to Photo Album".

Files: `server/web/index.html` (the page; the server fills in the API key),
`manifest.webmanifest` and the icons. The page also works on Android and desktop
browsers. Anyone who opens the address can use it (the key is in the page).

A native iOS app is possible later from the same `app/` code with Expo's cloud
build (`npx eas-cli build -p ios`), but it needs an Apple Developer account
($99/year) and installs via TestFlight or registered devices; or a Mac with
Xcode (`npx expo prebuild -p ios`, then open `ios/*.xcworkspace`).

## 4. Other hosting options (instead of this PC + tunnel)

Any host that runs Docker works; the included `server/Dockerfile` installs ffmpeg.

* **VPS** (Hetzner, DigitalOcean, Contabo, ~$5/month): most reliable.
  `docker build -t vdl server && docker run -d -p 8000:8000 -e API_KEY=choose-a-secret vdl`,
  then put it behind HTTPS (Caddy or Cloudflare Tunnel).
* **Render / Railway / Fly.io:** create a service from the `server` folder
  (Dockerfile), set `API_KEY`. Free tiers sleep and have small disks; fine for
  personal use.
* **Current setup:** this PC + Cloudflare Tunnel (section 1), free.

Note: YouTube often blocks datacenter IPs ("Sign in to confirm you're not a
bot"). A home connection (this PC + tunnel) avoids that; on a VPS you may need
`YTDLP_COOKIES`. If you move the server, point `ajnsapp.izonemax.com` there or change
the address in `app/src/server-config.ts` and rebuild.

Then set the https URL and API key in the app's Settings.

## Important: stores and rules

* **Google Play and the Apple App Store reject apps that download from YouTube**,
  and usually Instagram/TikTok/Facebook downloaders too (they break those
  platforms' terms of service and store policies). Expect rejection or removal if
  you submit it. The practical way to share it is the **APK** (Android
  sideloading) and TestFlight / a developer account on iOS.
* Downloading videos can break the platforms' **terms of service** and the
  creators' **copyright**. Use it for your own content, content you have
  permission to save, or content that is licensed for it.
* Running a public server for strangers makes you responsible for what it
  downloads: keep `API_KEY` set.
