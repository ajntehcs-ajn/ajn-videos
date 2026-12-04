"""
Video Downloader backend.

Resolves a social-media link with yt-dlp, offers quality choices, downloads
the chosen quality on the server (merging video + audio with ffmpeg when the
site serves them separately), then hands the finished file to the phone.

Run locally:
    .venv\\Scripts\\python -m uvicorn main:app --host 0.0.0.0 --port 8000

Environment variables (all optional):
    API_KEY          if set, every /api call must send header  X-API-Key: <value>
    YTDLP_COOKIES    path to a Netscape cookies.txt (default: server/cookies.txt if present;
                     helps with Instagram/Facebook
                     posts that need a login)
    DOWNLOAD_DIR     where finished files are kept (default: ./downloads)
    FILE_TTL_MIN     minutes a finished file is kept before cleanup (default 60)
    MAX_PARALLEL     concurrent downloads (default 3)
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from urllib.parse import quote, urljoin, urlparse

import httpx
import yt_dlp
from bs4 import BeautifulSoup
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, Response
from pydantic import BaseModel

# API key: the API_KEY variable wins, else the key saved in api-key.txt
# (start-server.ps1 creates that file on first run).
_key_file = Path(__file__).parent / "api-key.txt"
API_KEY = os.environ.get("API_KEY", "").strip() or (
    _key_file.read_text(encoding="utf-8").strip() if _key_file.exists() else "")
_COOKIE_FILE = Path(__file__).parent / "cookies.txt"


def cookies() -> str | None:
    """Logged-in cookies (Netscape cookies.txt) for Instagram & co: the YTDLP_COOKIES
    path, else server/cookies.txt when it exists (checked on every request, so
    dropping in a fresh file needs no restart)."""
    env = os.environ.get("YTDLP_COOKIES", "").strip()
    if env:
        return env
    return str(_COOKIE_FILE) if _COOKIE_FILE.exists() else None
DOWNLOAD_DIR = Path(os.environ.get("DOWNLOAD_DIR", Path(__file__).parent / "downloads"))
FILE_TTL = int(os.environ.get("FILE_TTL_MIN", "60")) * 60
MAX_PARALLEL = int(os.environ.get("MAX_PARALLEL", "3"))

DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)

# No /docs pages: the server is reachable from the internet through the tunnel.
app = FastAPI(title="Video Downloader API", version="1.0.0", docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

executor = ThreadPoolExecutor(max_workers=MAX_PARALLEL)
jobs: dict[str, dict[str, Any]] = {}
jobs_lock = threading.Lock()


def check_key(x_api_key: str | None = Header(default=None), key: str | None = Query(default=None)) -> None:
    # Header for the apps; ?key= lets Safari open a file link directly (web app fallback).
    if API_KEY and not secrets.compare_digest(x_api_key or key or "", API_KEY):
        raise HTTPException(status_code=401, detail="Missing or wrong API key")


def base_opts() -> dict[str, Any]:
    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "noplaylist": True,
        "socket_timeout": 30,
        "retries": 3,
    }
    if cookies():
        opts["cookiefile"] = cookies()
    return opts


URL_RE = re.compile(r"https?://\S+")


def clean_url(text: str) -> str:
    """Pull the first http(s) link out of whatever the user pasted
    (share sheets often add a caption around the link)."""
    m = URL_RE.search(text.strip())
    if not m:
        raise HTTPException(status_code=400, detail="That doesn't look like a link")
    return m.group(0).rstrip(").,]>'\"")


def friendly_error(e: Exception) -> str:
    msg = str(e)
    msg = re.sub(r"\x1b\[[0-9;]*m", "", msg).replace("ERROR: ", "")
    low = msg.lower()
    if "getaddrinfo" in low or "failed to resolve" in low or "name or service not known" in low:
        return "Couldn't open that address. Check the link."
    if "unsupported url" in low:
        return "This site or link isn't supported."
    if "private" in low or "login" in low or "cookies" in low or "sign in" in low:
        return "This post is private or needs a login (add a cookies.txt on the server)."
    if "not available" in low or "unavailable" in low:
        return "This video isn't available (removed, private or region-locked)."
    return msg[:300]


# ---------------------------------------------------------------- resolve

class ResolveIn(BaseModel):
    url: str


def build_options(info: dict[str, Any]) -> list[dict[str, Any]]:
    """Turn yt-dlp's raw format list into a few human choices."""
    formats = info.get("formats") or []
    heights: dict[int, int | None] = {}
    has_video = False
    has_audio = False
    for f in formats:
        v = f.get("vcodec")
        a = f.get("acodec")
        if v and v != "none":
            has_video = True
            h = f.get("height")
            if h:
                size = f.get("filesize") or f.get("filesize_approx")
                if h not in heights or (size and (heights[h] or 0) < size):
                    heights[h] = size
        if a and a != "none":
            has_audio = True

    # Single-file posts (some Instagram/X/TikTok items) may have no format list.
    if not formats:
        has_video = bool(info.get("url"))
        if info.get("height"):
            heights[info["height"]] = info.get("filesize")

    # Vertical videos (Reels, TikTok, Shorts) are labelled by their short side,
    # like phones and YouTube do: a 720x1280 video is "720p".
    vertical = bool(info.get("width") and info.get("height") and info["height"] > info["width"])
    aspect = (info["height"] / info["width"]) if vertical else 1.0

    options: list[dict[str, Any]] = []
    for h in sorted(heights, reverse=True):
        p = round(h / aspect) if vertical else h
        label = f"{p}p"
        if p >= 2160:
            label += " 4K"
        elif p >= 1440:
            label += " 2K"
        elif p >= 720:
            label += " HD"
        options.append({
            "id": f"v{h}",
            "label": label,
            "kind": "video",
            "ext": "mp4",
            "height": h,
            "p": p,
            "filesize": heights[h],
        })
    if has_video and not options:
        options.append({"id": "best", "label": "Best quality", "kind": "video",
                        "ext": "mp4", "height": None, "p": None, "filesize": None})
    if has_audio or has_video:
        options.append({"id": "audio", "label": "Audio only (M4A)", "kind": "audio",
                        "ext": "m4a", "height": None, "p": None, "filesize": None})
    return options


# ---------------------------------------------------------------- photos & any website
# When yt-dlp finds no video (photo posts, carousels, galleries, plain web pages,
# direct image links), gallery-dl lists the post's photos/videos; if that also
# finds nothing, the page itself is read for its videos and images.

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
IMG_EXT = {".jpg", ".jpeg", ".jfif", ".png", ".gif", ".webp", ".avif", ".bmp", ".tif", ".tiff", ".heic", ".heif"}
VID_EXT = {".mp4", ".m4v", ".mov", ".webm", ".mkv", ".m3u8", ".mpd"}
MAX_ITEMS = 60
MEDIA_TTL = 30 * 60
media_cache: dict[str, tuple[float, dict[str, Any]]] = {}


def ext_of(u: str) -> str:
    return Path(urlparse(u).path).suffix.lower()


def media_item(url: str, kind: str, width: Any = None, height: Any = None, thumb: str | None = None) -> dict[str, Any]:
    return {"url": url, "kind": kind, "width": width, "height": height,
            "thumb": thumb or (url if kind == "image" else None)}


def _text(v: Any) -> str | None:
    if isinstance(v, dict):
        v = v.get("name") or v.get("username") or v.get("nick")
    if isinstance(v, str) and v.strip():
        return re.sub(r"\s+", " ", v).strip()[:300]
    return None


def gallery_media(url: str) -> dict[str, Any] | None:
    """Ask gallery-dl (Instagram photos, Pinterest, X, Reddit, Imgur, Tumblr, Flickr,
    DeviantArt and ~300 more) for every photo/video in the post, without downloading."""
    cmd = [sys.executable, "-m", "gallery_dl", "-j", "--range", f"1-{MAX_ITEMS}"]
    if cookies():
        cmd += ["--cookies", cookies()]
    try:
        r = subprocess.run(cmd + [url], capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        msgs = json.loads(r.stdout or "[]")
    except Exception:
        return None
    items: list[dict[str, Any]] = []
    meta: dict[str, Any] = {}
    for m in msgs:
        if not isinstance(m, list) or len(m) < 2:
            continue
        if m[0] == 2 and isinstance(m[1], dict) and not meta:
            meta = m[1]
        elif m[0] == 3 and len(m) >= 3 and isinstance(m[1], str):
            kw = m[2] if isinstance(m[2], dict) else {}
            meta = meta or kw
            u = m[1]
            e = "." + str(kw.get("extension") or "").lower()
            if e in (".svg", ".ico") or ext_of(u) in (".svg", ".ico"):
                continue  # drawings/icons that phone galleries can't show
            kind = "video" if u.startswith("ytdl:") or e in VID_EXT or ext_of(u) in VID_EXT else "image"
            items.append(media_item(u.removeprefix("ytdl:"), kind, kw.get("width"), kw.get("height")))
    if not items:
        return None
    title = next((t for t in (_text(meta.get(k)) for k in
                  ("description", "content", "caption", "title", "grid_title", "auto_alt_text", "filename")) if t),
                 None)
    uploader = next((t for t in (_text(meta.get(k)) for k in
                     ("username", "fullname", "author", "user", "uploader", "owner")) if t), None)
    return {"title": title, "uploader": uploader, "site": str(meta.get("category") or "").title() or None,
            "items": items}


def _srcset_best(srcset: str) -> str | None:
    best, best_w = None, -1.0
    for part in srcset.split(","):
        bits = part.strip().split()
        if not bits:
            continue
        w = 0.0
        if len(bits) > 1:
            try:
                w = float(bits[1].rstrip("wx"))
            except ValueError:
                pass
        if w > best_w:
            best, best_w = bits[0], w
    return best


def page_media(url: str) -> dict[str, Any] | None:
    """Any website: a direct image/video link, or a page's videos and images
    (og:video / <video> / og:image / twitter:image / big <img> tags)."""
    headers = {"User-Agent": UA, "Accept-Language": "en-US,en;q=0.8"}
    try:
        with httpx.Client(follow_redirects=True, timeout=20, headers=headers) as c:
            with c.stream("GET", url) as r:
                if r.status_code >= 400:
                    return None
                ct = r.headers.get("content-type", "").split(";")[0].strip().lower()
                final = str(r.url)
                name = Path(urlparse(final).path).stem or None
                if ct.startswith("image/"):
                    return {"title": name or "Image", "uploader": None, "items": [media_item(final, "image")]}
                if ct.startswith("video/") or "mpegurl" in ct:
                    return {"title": name or "Video", "uploader": None, "items": [media_item(final, "video")]}
                if "html" not in ct:
                    return None
                raw = b""
                for chunk in r.iter_bytes():
                    raw += chunk
                    if len(raw) > 4_000_000:
                        break
                html = raw.decode(r.encoding or "utf-8", errors="replace")
    except Exception:
        return None

    soup = BeautifulSoup(html, "html.parser")

    def metas(*names: str) -> list[str]:
        out = []
        for tag in soup.find_all("meta"):
            key = (tag.get("property") or tag.get("name") or "").lower()
            if key in names and tag.get("content"):
                out.append(tag["content"])
        return out

    def absu(u: str) -> str:
        return urljoin(final, u.strip())

    videos: list[str] = []
    images: list[str] = []
    poster = None
    for v in metas("og:video:secure_url", "og:video:url", "og:video", "twitter:player:stream"):
        if ext_of(v) in VID_EXT:
            videos.append(absu(v))
    for tag in soup.find_all("video"):
        if tag.get("poster"):
            poster = poster or absu(tag["poster"])
        # one file per <video>: its own src, else its first MP4 <source>, else the first <source>
        srcs = [tag.get("src") or tag.get("data-src")]
        sources = [s.get("src") or s.get("data-src") for s in tag.find_all("source")]
        srcs += sorted((s for s in sources if s), key=lambda s: ext_of(s) != ".mp4")
        src = next((s for s in srcs if s and not s.startswith(("blob:", "data:"))), None)
        if src:
            videos.append(absu(src))
    for v in metas("og:image:secure_url", "og:image", "og:image:url", "twitter:image", "twitter:image:src"):
        images.append(absu(v))
    for tag in soup.find_all("link", rel="image_src"):
        if tag.get("href"):
            images.append(absu(tag["href"]))
    for img in soup.find_all("img"):
        src = None
        for attr in ("srcset", "data-srcset"):
            if img.get(attr):
                src = _srcset_best(img[attr])
                break
        src = src or img.get("data-src") or img.get("data-original") or img.get("data-lazy-src") or img.get("src")
        if not src or src.startswith("data:") or ext_of(src) in (".svg", ".ico"):
            continue
        try:  # skip icons, avatars and tracking pixels
            if int(img.get("width") or 999) < 150 or int(img.get("height") or 999) < 150:
                continue
        except ValueError:
            pass
        if re.search(r"(sprite|pixel|spacer|blank|1x1|favicon|emoji)", src, re.I):
            continue
        images.append(absu(src))

    seen: set[str] = set()
    items: list[dict[str, Any]] = []
    for kind, urls in (("video", videos), ("image", images)):
        for u in urls:
            if u.startswith("http") and u not in seen:
                seen.add(u)
                items.append(media_item(u, kind, thumb=poster if kind == "video" else None))
    if not items:
        return None
    title = (metas("og:title", "twitter:title") or [soup.title.string if soup.title and soup.title.string else ""])[0]
    return {"title": _text(title) or urlparse(final).netloc, "uploader": _text((metas("og:site_name") or [""])[0]),
            "items": items[:MAX_ITEMS]}


def media_lookup(url: str) -> dict[str, Any] | None:
    hit = media_cache.get(url)
    if hit and time.time() - hit[0] < MEDIA_TTL:
        return hit[1]
    if ext_of(url) in IMG_EXT:  # probably a direct image link: check that first
        res = page_media(url) or gallery_media(url)
    else:
        res = gallery_media(url) or page_media(url)
    if res:
        res.setdefault("site", None)
        res["site"] = res["site"] or urlparse(url).netloc.removeprefix("www.")
        media_cache[url] = (time.time(), res)
    return res


def media_response(url: str, res: dict[str, Any]) -> dict[str, Any]:
    items = res["items"]
    n_img = sum(1 for i in items if i["kind"] == "image")
    n_vid = len(items) - n_img
    if len(items) == 1:
        label = "Photo" if n_img else "Video"
    else:
        parts = ([f"{n_img} photo{'s' * (n_img > 1)}"] if n_img else []) + \
                ([f"{n_vid} video{'s' * (n_vid > 1)}"] if n_vid else [])
        label = "All: " + " + ".join(parts)
    # Thumbnails go through the server (/api/thumb): many sites refuse images to other
    # apps (hotlink protection), and small JPEGs keep a 60-photo grid light on the phone.
    def proxied(u: str | None) -> str | None:
        return f"/api/thumb?u={quote(u, safe='')}&r={quote(url, safe='')}" if u else None

    thumb = proxied(next((i["thumb"] for i in items if i.get("thumb")), None))
    return {
        "url": url,
        "title": res.get("title") or "Photos",
        "uploader": res.get("uploader"),
        "duration": None,
        "thumbnail": thumb,
        "site": res.get("site"),
        "options": [{"id": "media", "label": label, "kind": "image" if n_img else "video",
                     "ext": "jpg" if n_img else "mp4", "height": None, "p": None, "filesize": None}],
        "media": [{"i": n, "kind": i["kind"], "thumb": proxied(i.get("thumb")), "width": i.get("width"),
                   "height": i.get("height")} for n, i in enumerate(items)],
    }


IMG_TYPES = {"image/jpeg": ".jpg", "image/png": ".png", "image/gif": ".gif", "image/webp": ".webp",
             "image/avif": ".avif", "image/bmp": ".bmp", "image/tiff": ".tif", "image/heic": ".heic",
             "image/heif": ".heif"}


def fetch_image(url: str, out: Path, referer: str) -> Path:
    headers = {"User-Agent": UA, "Referer": referer, "Accept": "image/avif,image/webp,image/*,*/*;q=0.8"}
    with httpx.Client(follow_redirects=True, timeout=60, headers=headers) as c:
        with c.stream("GET", url) as r:
            r.raise_for_status()
            ct = r.headers.get("content-type", "").split(";")[0].strip().lower()
            ext = IMG_TYPES.get(ct) or (ext_of(str(r.url)) if ext_of(str(r.url)) in IMG_EXT else None)
            if not ext:
                raise RuntimeError(f"Not an image ({ct or 'unknown type'})")
            path = out.with_suffix(ext)
            with open(path, "wb") as f:
                for chunk in r.iter_bytes():
                    f.write(chunk)
    # Phone galleries can't all show AVIF/BMP/TIFF (and old ones not WebP): save those as JPEG.
    if ext in (".avif", ".bmp", ".tif", ".jfif") or (ext == ".webp" and not _animated(path)):
        try:
            from PIL import Image
            with Image.open(path) as im:
                jpg = path.with_suffix(".jpg")
                im.convert("RGB").save(jpg, "JPEG", quality=93)
            path.unlink(missing_ok=True)
            path = jpg
        except Exception:
            pass  # keep the original file
    return path


def _animated(path: Path) -> bool:
    try:
        from PIL import Image
        with Image.open(path) as im:
            return bool(getattr(im, "is_animated", False))
    except Exception:
        return True


def fetch_video(url: str, out_dir: Path, stem: str, referer: str) -> Path:
    opts = base_opts() | {
        "format": "bv*[vcodec^=avc]+ba/b[ext=mp4]/bv*+ba/b",
        "merge_output_format": "mp4",
        "outtmpl": str(out_dir / f"{stem}.%(ext)s"),
        "http_headers": {"Referer": referer, "User-Agent": UA},
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        ydl.extract_info(url, download=True)
    found = [p for p in out_dir.glob(stem + ".*") if not p.name.endswith((".part", ".ytdl"))]
    if not found:
        raise RuntimeError("No video file was produced")
    return max(found, key=lambda p: p.stat().st_size)


# The Android app itself: open https://ajnsapp.izonemax.com/app on the phone to install.
APK_PATH = Path(__file__).resolve().parent.parent / "VideoDownloader.apk"


APP_NAME = "Video Downloader by AJN"

APP_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{name}</title>
<meta name="description" content="Paste a link, save videos and photos to your phone. Android app.">
<meta property="og:title" content="{name}">
<meta property="og:description" content="Paste a link, save videos and photos to your phone. Android app and iPhone web app.">
<meta property="og:type" content="website">
<meta property="og:url" content="https://ajnsapp.izonemax.com/app">
<meta property="og:image" content="https://ajnsapp.izonemax.com/app/icon.png">
<meta name="robots" content="noindex">
<link rel="icon" href="/app/icon.png">
<style>
  body {{ margin:0; background:#0E0F13; color:#F2F3F7; font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;
         min-height:100vh; display:flex; align-items:center; justify-content:center; }}
  .card {{ max-width:420px; padding:32px 24px; text-align:center; }}
  img {{ width:96px; height:96px; border-radius:22px; }}
  h1 {{ font-size:28px; margin:18px 0 6px; }}
  .by {{ color:#FF3D57; font-weight:700; }}
  p {{ color:#8C90A0; line-height:1.5; }}
  a.btn {{ display:block; background:#FF3D57; color:#fff; text-decoration:none; font-weight:700; font-size:18px;
          padding:16px; border-radius:14px; margin:26px 0 8px; }}
  .size {{ color:#8C90A0; font-size:13px; }}
  ol {{ text-align:left; color:#C9CCD6; line-height:1.7; padding-left:20px; margin-top:28px; }}
</style>
</head>
<body>
<div class="card">
  <img src="/app/icon.png" alt="">
  <h1>Video Downloader <span class="by">by AJN</span></h1>
  <p>Paste a link from YouTube, Instagram, TikTok, Facebook, X or any website, and save its videos and photos to your gallery.</p>
  <a class="btn" href="/app/download">Download for Android</a>
  <div class="size">APK &middot; {size} MB</div>
  <a class="btn" href="/" style="background:#181A21;border:1px solid #262935;margin-top:14px">iPhone? Open the web app</a>
  <div class="size">In Safari: Share &rarr; Add to Home Screen</div>
  <ol>
    <li>Tap <b>Download for Android</b>, then open the file.</li>
    <li>If asked, allow <b>Install unknown apps</b>.</li>
    <li>If Play Protect warns, tap <b>More details &rarr; Install anyway</b>.</li>
  </ol>
  <div class="size" style="margin-top:22px">Downloads are logged (phone model, country) to count installs.</div>
</div>
</body>
</html>"""


@app.get("/app")
def app_page() -> HTMLResponse:
    if not APK_PATH.exists():
        raise HTTPException(status_code=404, detail="The app file isn't on the server yet")
    size = round(APK_PATH.stat().st_size / 1024 / 1024)
    # Ask Chrome for the real phone model and Android version on the next request
    # (the Download tap): its normal User-Agent hides them ("Android 10; K").
    return HTMLResponse(APP_PAGE.format(name=APP_NAME, size=size), headers={
        "Accept-CH": "Sec-CH-UA-Model, Sec-CH-UA-Platform-Version, Sec-CH-UA-Full-Version-List"})


# ---------------------------------------------------------------- download log
# Every APK download is appended to downloads-log.jsonl (one JSON object per line):
# time, IP and country (from Cloudflare), phone model, OS, browser.
# See them at /app/stats?key=<API key>.

DL_LOG = Path(__file__).parent / "downloads-log.jsonl"
dl_lock = threading.Lock()


def _hint(v: str | None) -> str | None:
    v = (v or "").strip().strip('"')
    return v or None


def parse_device(ua: str, model_hint: str | None, os_hint: str | None) -> dict[str, str | None]:
    model = os_name = browser = None
    m = re.search(r"Android ([\d.]+)(?:; ([^;)]+))?", ua)
    if m:
        os_name = "Android " + m.group(1)
        raw = (m.group(2) or "").split(" Build/")[0].strip()
        if raw and raw not in ("K", "wv", "Mobile"):
            model = raw
    elif "iPhone" in ua or "iPad" in ua:
        m = re.search(r"OS (\d+[_\d]*)", ua)
        model = "iPad" if "iPad" in ua else "iPhone"
        os_name = "iOS " + m.group(1).replace("_", ".") if m else "iOS"
    elif "Windows" in ua:
        os_name = "Windows"
    elif "Mac OS X" in ua:
        os_name = "macOS"
    elif "Linux" in ua:
        os_name = "Linux"
    if model_hint:
        model = model_hint
    if os_hint and os_name and os_name.startswith("Android"):
        os_name = "Android " + os_hint.split(".")[0]
    for name, pat in (("Samsung Internet", r"SamsungBrowser/([\d.]+)"), ("Edge", r"EdgA?/([\d.]+)"),
                      ("Opera", r"OPR/([\d.]+)"), ("Firefox", r"(?:Firefox|FxiOS)/([\d.]+)"),
                      ("MIUI Browser", r"XiaoMi/MiuiBrowser/([\d.]+)"), ("UC Browser", r"UCBrowser/([\d.]+)"),
                      ("Chrome", r"(?:Chrome|CriOS)/([\d.]+)"), ("Safari", r"Version/([\d.]+).*Safari"),
                      ("Download manager", r"(?:okhttp|Dalvik|DownloadManager)")):
        m = re.search(pat, ua)
        if m:
            browser = name + (" " + m.group(1).split(".")[0] if m.groups() else "")
            break
    return {"model": model, "os": os_name, "browser": browser}


def log_download(request: Request) -> None:
    rng = request.headers.get("range", "")
    if rng and not rng.replace(" ", "").startswith("bytes=0-"):
        return  # a resumed/partial piece of a download already logged
    h = request.headers
    ua = h.get("user-agent", "")
    entry = {
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "ip": h.get("cf-connecting-ip") or (request.client.host if request.client else None),
        "country": h.get("cf-ipcountry"),
        **parse_device(ua, _hint(h.get("sec-ch-ua-model")), _hint(h.get("sec-ch-ua-platform-version"))),
        "ua": ua[:300],
    }
    with dl_lock, open(DL_LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


@app.get("/app/download")
def download_apk(request: Request) -> FileResponse:
    if not APK_PATH.exists():
        raise HTTPException(status_code=404, detail="The app file isn't on the server yet")
    try:
        log_download(request)
    except Exception:
        pass  # never block the download because of the log
    return FileResponse(APK_PATH, media_type="application/vnd.android.package-archive",
                        filename="AJN-Videos.apk",
                        headers={"Cache-Control": "no-cache"})


COUNTRIES = {"AE": "UAE", "IN": "India", "SA": "Saudi Arabia", "QA": "Qatar", "OM": "Oman", "KW": "Kuwait",
             "BH": "Bahrain", "US": "USA", "GB": "UK", "PK": "Pakistan", "BD": "Bangladesh", "LK": "Sri Lanka",
             "NP": "Nepal", "PH": "Philippines", "EG": "Egypt", "CA": "Canada", "AU": "Australia", "DE": "Germany"}


@app.get("/app/stats", dependencies=[Depends(check_key)])
def app_stats() -> HTMLResponse:
    """Private: who downloaded the APK. Open /app/stats?key=<API key>."""
    from collections import Counter
    from html import escape as e
    rows: list[dict[str, Any]] = []
    if DL_LOG.exists():
        for line in DL_LOG.read_text(encoding="utf-8").splitlines():
            try:
                rows.append(json.loads(line))
            except ValueError:
                pass
    rows.reverse()
    country = lambda c: COUNTRIES.get(c or "", c or "?")  # noqa: E731
    phones = Counter(r.get("model") or r.get("os") or "Unknown" for r in rows)
    places = Counter(country(r.get("country")) for r in rows)
    today = time.strftime("%Y-%m-%d")
    chips = lambda c: "".join(f"<span class=chip>{e(k)} <b>{v}</b></span>" for k, v in c.most_common(12))  # noqa: E731
    trs = "".join(
        f"<tr><td>{e(r.get('time', ''))}</td><td><b>{e(r.get('model') or '—')}</b><br><small>{e(r.get('os') or '')}"
        f"</small></td><td>{e(r.get('browser') or '')}</td><td>{e(country(r.get('country')))}</td>"
        f"<td><small>{e(r.get('ip') or '')}</small></td></tr>" for r in rows[:500])
    html = f"""<!DOCTYPE html><html><head><meta charset=utf-8>
<meta name=viewport content="width=device-width, initial-scale=1"><meta name=robots content=noindex>
<title>AJN Videos · downloads</title><style>
body{{margin:0;background:#0E0F13;color:#F2F3F7;font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif}}
main{{max-width:900px;margin:0 auto;padding:22px 16px 40px}} h1{{font-size:22px;margin:0 0 4px}} h1 span{{color:#FF3D57}}
.kpis{{display:flex;gap:10px;margin:18px 0}} .kpi{{flex:1;background:#181A21;border:1px solid #262935;border-radius:12px;padding:12px}}
.kpi b{{display:block;font-size:26px}} .kpi small,small{{color:#8C90A0}} h2{{font-size:14px;margin:20px 0 8px}}
.chip{{display:inline-block;background:#181A21;border:1px solid #262935;border-radius:8px;padding:5px 9px;margin:0 6px 6px 0;font-size:13px}}
.chip b{{color:#FF3D57}} table{{width:100%;border-collapse:collapse;font-size:13px}}
td,th{{text-align:left;padding:8px 6px;border-bottom:1px solid #262935;vertical-align:top}} th{{color:#8C90A0;font-weight:600}}
</style></head><body><main>
<h1>AJN Videos <span>downloads</span></h1><small>Every tap on "Download for Android" since the log started. Newest first.</small>
<div class=kpis><div class=kpi><b>{len(rows)}</b><small>downloads</small></div>
<div class=kpi><b>{sum(1 for r in rows if r.get('time', '').startswith(today))}</b><small>today</small></div>
<div class=kpi><b>{len({r.get('ip') for r in rows})}</b><small>different IPs</small></div></div>
<h2>Phones</h2>{chips(phones) or '<small>None yet</small>'}<h2>Countries</h2>{chips(places) or '<small>None yet</small>'}
<h2>All downloads</h2><table><tr><th>Time</th><th>Phone</th><th>Browser</th><th>Country</th><th>IP</th></tr>{trs}</table>
</main></body></html>"""
    return HTMLResponse(html, headers={"Cache-Control": "no-store"})


@app.get("/app/icon.png")
def app_icon() -> FileResponse:
    return FileResponse(Path(__file__).resolve().parent.parent / "app" / "assets" / "icon.png",
                        media_type="image/png")


WEB_DIR = Path(__file__).resolve().parent / "web"


@app.get("/")
def web_app() -> HTMLResponse:
    """iPhone (and any browser) version: open ajnsapp.izonemax.com in Safari,
    then Share -> Add to Home Screen."""
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8").replace("__API_KEY__", API_KEY)
    return HTMLResponse(html, headers={"Cache-Control": "no-cache"})


@app.get("/manifest.webmanifest")
def web_manifest() -> FileResponse:
    return FileResponse(WEB_DIR / "manifest.webmanifest", media_type="application/manifest+json")


@app.get("/{name}.png")
def web_icon(name: str) -> FileResponse:
    if name not in ("apple-touch-icon", "icon-192", "icon-512"):
        raise HTTPException(status_code=404)
    return FileResponse(WEB_DIR / f"{name}.png", media_type="image/png")


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {"ok": True, "yt_dlp": yt_dlp.version.__version__,
            "ffmpeg": bool(shutil.which("ffmpeg")), "auth": bool(API_KEY)}


@app.post("/api/resolve", dependencies=[Depends(check_key)])
async def resolve(body: ResolveIn) -> dict[str, Any]:
    url = clean_url(body.url)

    loop = asyncio.get_running_loop()

    def work() -> dict[str, Any]:
        with yt_dlp.YoutubeDL(base_opts()) as ydl:
            return ydl.extract_info(url, download=False)

    async def photos_or(error: str) -> dict[str, Any]:
        res = await loop.run_in_executor(None, media_lookup, url)
        if not res:
            # Remember which links fail (server/failed-links.log) to see which sites need work.
            try:
                with open(Path(__file__).parent / "failed-links.log", "a", encoding="utf-8") as f:
                    f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}\t{url}\t{error}\n")
            except OSError:
                pass
            if "instagram.com" in url and not cookies():
                error = ("Instagram photo posts need a login. Add your Instagram cookies.txt on the "
                         "server (videos/reels work without it).")
            raise HTTPException(status_code=422, detail=error)
        return media_response(url, res)

    if ext_of(url) in IMG_EXT:  # direct image link
        return await photos_or("Couldn't download this image.")
    try:
        info = await loop.run_in_executor(None, work)
    except Exception as e:  # yt-dlp raises many types: no video here, try photos / the page itself
        return await photos_or(friendly_error(e))

    if info.get("_type") == "playlist":
        entries = [e for e in (info.get("entries") or []) if e]
        if not entries:
            return await photos_or("No video or photo found in this post.")
        info = entries[0]
    if not build_options(info):
        return await photos_or("No video or photo found in this post.")

    thumb = info.get("thumbnail")
    if not thumb and info.get("thumbnails"):
        thumb = info["thumbnails"][-1].get("url")

    return {
        "url": info.get("webpage_url") or url,
        "title": info.get("title") or info.get("description") or "Video",
        "uploader": info.get("uploader") or info.get("channel") or info.get("uploader_id"),
        "duration": info.get("duration"),
        "thumbnail": thumb,
        "site": info.get("extractor_key") or info.get("extractor"),
        "options": build_options(info),
    }


# ---------------------------------------------------------------- download jobs

class JobIn(BaseModel):
    url: str
    option: str = "best"  # an option id from /api/resolve ("media" = the post's photos/videos)
    pick: list[int] | None = None  # for "media": which items (indexes from /api/resolve "media"); all if empty
    ios: bool = False  # convert VP9/AV1/Opus to H.264/AAC MP4 so iPhone Photos accepts it


def format_for(option: str) -> tuple[str, dict[str, Any]]:
    """Map an option id to a yt-dlp format selector + extra options.
    H.264/AAC is preferred so the file plays and saves on every phone gallery
    (iOS Photos rejects VP9/AV1)."""
    if option == "audio":
        return "ba[ext=m4a]/ba/b", {
            "postprocessors": [{"key": "FFmpegExtractAudio", "preferredcodec": "m4a"}],
        }
    if option == "quick":
        # iPhone Shortcut: best quality up to 1080p by the SHORT side (so a 1080x1920
        # reel counts as 1080p), H.264/AAC preferred so Photos accepts it.
        return "bv*+ba/b", {
            "merge_output_format": "mp4",
            "format_sort": ["res:1080", "vcodec:h264", "acodec:aac", "ext:mp4:m4a"],
        }
    m = re.fullmatch(r"v(\d+)", option)
    if m:
        h = int(m.group(1))
        sel = (f"bv*[height<={h}][vcodec^=avc1]+ba[ext=m4a]/"
               f"bv*[height<={h}][vcodec^=avc]+ba/"
               f"b[height<={h}][ext=mp4]/"
               f"bv*[height<={h}]+ba/b[height<={h}]/b")
    else:
        sel = "bv*[vcodec^=avc1]+ba[ext=m4a]/b[ext=mp4]/bv*+ba/b"
    return sel, {"merge_output_format": "mp4"}


# ---------------------------------------------------------------- iPhone-ready video
# iPhone Photos only accepts H.264 or HEVC (tagged hvc1) video with AAC/MP3 audio in
# MP4/MOV. Instagram often serves VP9, YouTube 1440p/4K is VP9/AV1, some sites use
# Opus audio: those open only in VLC. For iPhone jobs the server converts them.
IOS_VIDEO = {"h264", "hevc"}
IOS_AUDIO = {"aac", "mp3", "alac"}
_encoder: str | None = None


def probe(path: Path) -> dict[str, Any]:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                        "stream=codec_type,codec_name,codec_tag_string,width,height:format=duration,bit_rate",
                        "-of", "json", str(path)], capture_output=True, text=True, timeout=60,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return json.loads(r.stdout or "{}")


def h264_encoder() -> str:
    """AMD/Intel/NVIDIA hardware H.264 if it works on this PC (much faster), else libx264."""
    global _encoder
    if _encoder is None:
        _encoder = "libx264"
        for enc in ("h264_amf", "h264_nvenc", "h264_qsv"):
            r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                                "testsrc2=size=1280x720:rate=30", "-t", "0.5", "-c:v", enc, "-f", "null", "-"],
                               capture_output=True, timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if r.returncode == 0:
                _encoder = enc
                break
    return _encoder


def make_ios_ready(path: Path, job: dict[str, Any]) -> Path:
    info = probe(path)
    streams = info.get("streams") or []
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    a = next((s for s in streams if s.get("codec_type") == "audio"), None)
    v_ok = v is None or v.get("codec_name") in IOS_VIDEO
    a_ok = a is None or a.get("codec_name") in IOS_AUDIO
    hevc_tag_ok = not v or v.get("codec_name") != "hevc" or v.get("codec_tag_string") == "hvc1"
    if v_ok and a_ok and hevc_tag_ok and path.suffix.lower() in (".mp4", ".mov", ".m4v"):
        return path

    out = path.with_name(path.stem + "_ios.mp4")
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(path), "-map", "0:v:0?", "-map", "0:a:0?"]
    if v_ok:
        cmd += ["-c:v", "copy"] + (["-tag:v", "hvc1"] if v and v.get("codec_name") == "hevc" else [])
    else:
        h = min(int(v.get("width") or 1920), int(v.get("height") or 1080))  # short side: 1080 for a 1080x1920 reel
        cap = 5e6 if h <= 720 else 9e6 if h <= 1080 else 16e6 if h <= 1440 else 30e6
        # H.264 needs ~1.4x the bitrate of VP9/AV1 for the same look; never above the
        # cap for this size, never below 1.5 Mbit/s.
        src = float((info.get("format") or {}).get("bit_rate") or 0)
        rate = str(int(max(1.5e6, min(cap, src * 1.4)) if src else cap))
        enc = h264_encoder()
        cmd += ["-c:v", enc, "-pix_fmt", "yuv420p"]
        if enc == "libx264":
            cmd += ["-preset", "veryfast", "-crf", "20"]
        else:
            cmd += ["-b:v", rate, "-maxrate", rate]
            if enc == "h264_amf":
                cmd += ["-quality", "balanced"]
    cmd += (["-c:a", "copy"] if a_ok else ["-c:a", "aac", "-b:a", "192k"]) if a else []
    cmd += ["-movflags", "+faststart", "-progress", "pipe:1", "-nostats", str(out)]

    duration = float((info.get("format") or {}).get("duration") or 0)
    with jobs_lock:
        job.update(stage="converting", progress=0)
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    for line in p.stdout:  # ffmpeg -progress: out_time_us=...
        if line.startswith("out_time_us=") and duration:
            try:
                done = int(line.split("=")[1]) / 1e6
                with jobs_lock:
                    job["progress"] = round(min(99.0, done / duration * 100), 1)
            except ValueError:
                pass
    err = p.stderr.read()
    if p.wait() != 0 or not out.exists():
        if h264_encoder() != "libx264" and not v_ok:  # hardware encoder failed on this video: retry in software
            global _encoder
            _encoder = "libx264"
            out.unlink(missing_ok=True)
            return make_ios_ready(path, job)
        raise RuntimeError("Couldn't convert the video for iPhone: " + err[-200:])
    path.unlink(missing_ok=True)
    return out


def safe_name(title: str) -> str:
    name = re.sub(r'[\\/:*?"<>|\r\n\t]+', " ", title).strip()
    name = re.sub(r"\s+", " ", name)
    return (name[:80] or "video").strip(" .")


MIME = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".gif": "image/gif",
        ".webp": "image/webp", ".avif": "image/avif", ".heic": "image/heic", ".heif": "image/heif",
        ".bmp": "image/bmp", ".tif": "image/tiff", ".mp4": "video/mp4", ".m4a": "audio/mp4",
        ".webm": "video/webm", ".mov": "video/quicktime", ".mkv": "video/x-matroska"}


def file_entry(path: Path, filename: str) -> dict[str, Any]:
    mime = MIME.get(path.suffix.lower(), "application/octet-stream")
    kind = mime.split("/")[0] if mime.split("/")[0] in ("image", "video", "audio") else "video"
    return {"path": str(path), "filename": filename, "size": path.stat().st_size, "mime": mime, "kind": kind}


def finish(job: dict[str, Any], files: list[dict[str, Any]]) -> None:
    with jobs_lock:
        job.update(status="done", stage="done", progress=100, files=files, finished_at=time.time(),
                   # first file also at the top level, for older app versions and the Shortcut
                   path=files[0]["path"], filename=files[0]["filename"], size=sum(f["size"] for f in files))


def run_media_job(job: dict[str, Any], out_dir: Path, first_only: bool = False) -> None:
    res = media_lookup(job["url"])
    if not res:
        raise RuntimeError("No video or photo found at this link.")
    items = res["items"]
    pick = [i for i in (job.get("pick") or []) if 0 <= i < len(items)]
    chosen = [items[i] for i in pick] if pick else items
    if first_only:
        chosen = chosen[:1]
    title = safe_name(res.get("title") or "photo")[:50]
    files: list[dict[str, Any]] = []
    last_error: Exception | None = None
    for n, it in enumerate(chosen):
        with jobs_lock:
            job.update(status="running", stage="downloading", progress=round(n / len(chosen) * 100, 1),
                       item=n + 1, items=len(chosen))
        stem = f"{n + 1:02d}"
        try:
            if it["kind"] == "video":
                path = fetch_video(it["url"], out_dir, stem, job["url"])
                if job.get("ios"):
                    path = make_ios_ready(path, job)
            else:
                path = fetch_image(it["url"], out_dir / stem, job["url"])
        except Exception as e:  # skip a broken item, keep the rest
            last_error = e
            continue
        suffix = f"_{n + 1}" if len(chosen) > 1 else ""
        files.append(file_entry(path, f"{title}{suffix}{path.suffix}"))
    if not files:
        raise RuntimeError(friendly_error(last_error) if last_error else "Nothing could be downloaded.")
    finish(job, files)


def run_job(job_id: str) -> None:
    job = jobs[job_id]
    out_dir = DOWNLOAD_DIR / job_id
    out_dir.mkdir(parents=True, exist_ok=True)
    if job["option"] == "media":
        try:
            run_media_job(job, out_dir)
        except Exception as e:
            with jobs_lock:
                job.update(status="error", error=friendly_error(e), finished_at=time.time())
            shutil.rmtree(out_dir, ignore_errors=True)
        return
    fmt, extra = format_for(job["option"])

    def hook(d: dict[str, Any]) -> None:
        if d.get("status") == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            done = d.get("downloaded_bytes") or 0
            with jobs_lock:
                job["downloaded"] = done
                job["total"] = total
                # Progress of the current part (video and audio may come as two parts).
                if total:
                    job["progress"] = round(done / total * 100, 1)
                job["speed"] = d.get("speed")
        elif d.get("status") == "finished":
            with jobs_lock:
                job["stage"] = "processing"

    opts = base_opts() | {
        "format": fmt,
        "outtmpl": str(out_dir / "%(id)s.%(ext)s"),
        "progress_hooks": [hook],
        "concurrent_fragment_downloads": 4,
        **extra,
    }
    try:
        with jobs_lock:
            job["status"] = "running"
            job["stage"] = "downloading"
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(job["url"], download=True)
            if info.get("_type") == "playlist":
                info = next(e for e in info["entries"] if e)
        files = [p for p in out_dir.iterdir() if p.is_file() and not p.name.endswith((".part", ".ytdl"))]
        if not files:
            raise RuntimeError("Download finished but no file was produced")
        f = max(files, key=lambda p: p.stat().st_size)
        if job.get("ios") and job["option"] != "audio":
            f = make_ios_ready(f, job)
        finish(job, [file_entry(f, f"{safe_name(info.get('title') or 'video')}{f.suffix}")])
    except Exception as e:
        if job["option"] == "quick":
            # Shortcut with a photo post or a plain page: save its first photo/video instead.
            try:
                shutil.rmtree(out_dir, ignore_errors=True)
                out_dir.mkdir(parents=True, exist_ok=True)
                run_media_job(job, out_dir, first_only=True)
                return
            except Exception:
                pass
        with jobs_lock:
            job.update(status="error", error=friendly_error(e), finished_at=time.time())
        shutil.rmtree(out_dir, ignore_errors=True)


def public(job: dict[str, Any]) -> dict[str, Any]:
    keys = ("id", "status", "stage", "progress", "downloaded", "total", "speed",
            "filename", "size", "error", "option", "item", "items")
    out = {k: job.get(k) for k in keys}
    out["files"] = [{"name": f["filename"], "size": f["size"], "mime": f["mime"], "kind": f["kind"]}
                    for f in job.get("files") or []]
    return out


@app.post("/api/jobs", dependencies=[Depends(check_key)])
def create_job(body: JobIn) -> dict[str, Any]:
    job_id = uuid.uuid4().hex
    job = {"id": job_id, "url": clean_url(body.url), "option": body.option, "pick": body.pick, "ios": body.ios,
           "status": "queued", "stage": "queued", "progress": 0, "created_at": time.time()}
    with jobs_lock:
        jobs[job_id] = job
    executor.submit(run_job, job_id)
    return public(job)


QUICK_LIMIT = 95  # seconds; Cloudflare gives up on a response after 100 s


@app.get("/api/quick", dependencies=[Depends(check_key)])
async def quick(url: str, audio: bool = False) -> FileResponse:
    """One step for the iPhone Shortcut: link in, finished video out.
    GET /api/quick?key=KEY&url=<video link>  ->  the MP4 file (best up to 1080p)."""
    job_id = uuid.uuid4().hex
    job = {"id": job_id, "url": clean_url(url), "option": "audio" if audio else "quick", "ios": True,
           "status": "queued", "stage": "queued", "progress": 0, "created_at": time.time()}
    with jobs_lock:
        jobs[job_id] = job
    fut = asyncio.get_running_loop().run_in_executor(executor, run_job, job_id)
    try:
        await asyncio.wait_for(asyncio.shield(fut), timeout=QUICK_LIMIT)
    except asyncio.TimeoutError:
        raise HTTPException(status_code=504, detail="This video takes too long for the Shortcut. "
                                                    "Use the AJN web app instead.")
    if job.get("status") != "done":
        raise HTTPException(status_code=422, detail=job.get("error") or "Download failed")
    f = job["files"][0]
    name = "AJN-" + {"image": "photo", "audio": "audio"}.get(f["kind"], "video") + Path(f["path"]).suffix
    return FileResponse(f["path"], media_type=f["mime"], filename=name)


thumb_cache: dict[str, bytes] = {}


@app.get("/api/thumb", dependencies=[Depends(check_key)])
def thumb(u: str, r: str = "") -> Response:
    """A small JPEG preview of a photo found by /api/resolve (fetched with the page as Referer)."""
    if not u.startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="Bad image link")
    data = thumb_cache.get(u)
    if data is None:
        from io import BytesIO

        from PIL import Image
        headers = {"User-Agent": UA, "Accept": "image/avif,image/webp,image/*,*/*;q=0.8"}
        if r.startswith(("http://", "https://")):
            headers["Referer"] = r
        try:
            with httpx.Client(follow_redirects=True, timeout=20, headers=headers) as c:
                res = c.get(u)
                res.raise_for_status()
                if len(res.content) > 25_000_000:
                    raise ValueError("too big")
            with Image.open(BytesIO(res.content)) as im:
                im.thumbnail((480, 480))
                out = BytesIO()
                im.convert("RGB").save(out, "JPEG", quality=80)
                data = out.getvalue()
        except Exception:
            raise HTTPException(status_code=404, detail="No preview")
        if len(thumb_cache) > 500:
            thumb_cache.clear()
        thumb_cache[u] = data
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})


@app.get("/api/jobs/{job_id}", dependencies=[Depends(check_key)])
def get_job(job_id: str) -> dict[str, Any]:
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Unknown job")
    return public(job)


@app.get("/api/jobs/{job_id}/file", dependencies=[Depends(check_key)])
def get_file(job_id: str, i: int = 0) -> FileResponse:
    """The finished file; ?i=N picks the N-th file of a photo/carousel job."""
    job = jobs.get(job_id)
    files = (job or {}).get("files") or []
    if not job or job.get("status") != "done" or not 0 <= i < len(files) or not Path(files[i]["path"]).exists():
        raise HTTPException(status_code=404, detail="File not ready")
    f = files[i]
    return FileResponse(f["path"], media_type=f["mime"], filename=f["filename"])


# ---------------------------------------------------------------- cleanup

async def cleanup_loop() -> None:
    while True:
        await asyncio.sleep(300)
        now = time.time()
        with jobs_lock:
            stale = [j for j in jobs.values()
                     if j.get("finished_at") and now - j["finished_at"] > FILE_TTL]
            for j in stale:
                jobs.pop(j["id"], None)
        for j in stale:
            shutil.rmtree(DOWNLOAD_DIR / j["id"], ignore_errors=True)


@app.on_event("startup")
async def startup() -> None:
    # Remove leftovers from a previous run.
    for p in DOWNLOAD_DIR.iterdir():
        if p.is_dir():
            shutil.rmtree(p, ignore_errors=True)
    asyncio.create_task(cleanup_loop())
