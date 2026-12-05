"""Downloading media from user-supplied URLs (the "add from a URL" upload).

"Preview" downloads the file once into the cache folder as a *pending*
download (data file + small JSON sidecar). The preview, tag suggestions and
the final upload all use that copy. Pending downloads belong to the user who
made them and are removed after a few hours if never uploaded.

Because the server makes the request, only public http(s) hosts are allowed
by default, and every redirect hop is validated again."""
import glob
import ipaddress
import json
import os
import re
import socket
import time
import uuid
from urllib.parse import unquote, urljoin, urlsplit

import requests
from flask import current_app
from flask_login import current_user
from PIL import Image
from werkzeug.utils import secure_filename

from . import media as mediautil

TOKEN_RE = re.compile(r"^[0-9a-f]{32}$")
MAX_REDIRECTS = 5
DOWNLOAD_DEADLINE = 120          # seconds for the whole download
STALE_AFTER = 6 * 3600           # pending downloads older than this are deleted
PIL_EXTS = {"JPEG": ".jpg", "PNG": ".png", "GIF": ".gif", "WEBP": ".webp", "BMP": ".bmp"}
VIDEO_MIME_EXTS = {
    "video/mp4": ".mp4", "video/webm": ".webm", "video/quicktime": ".mov",
    "video/x-matroska": ".mkv", "video/x-msvideo": ".avi",
}
UNSUPPORTED = "That URL does not point to a supported image or video."


class RemoteError(Exception):
    """A problem that can be shown to the user as-is."""


def _cache_dir():
    return current_app.config["CACHE_FOLDER"]


def _meta_path(token):
    return os.path.join(_cache_dir(), f"url_{token}.json")


def _remove(path):
    try:
        os.remove(path)
    except OSError:
        pass


def _cleanup_stale():
    cutoff = time.time() - STALE_AFTER
    for path in glob.glob(os.path.join(_cache_dir(), "url_*")):
        try:
            if os.path.getmtime(path) < cutoff:
                os.remove(path)
        except OSError:
            pass


# ---------------------------------------------------------------- fetching
def _check_host(hostname, port):
    """Refuse hosts that resolve to loopback/private/link-local addresses."""
    if current_app.config["URL_UPLOAD_ALLOW_PRIVATE"]:
        return
    try:
        infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError):
        raise RemoteError("That host could not be found.")
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.version == 6 and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        if not ip.is_global:
            raise RemoteError("That address is not allowed.")


def _open(url):
    """GET with manual redirect handling so every hop is validated."""
    for _ in range(MAX_REDIRECTS + 1):
        try:
            parts = urlsplit(url)
            port = parts.port or (443 if parts.scheme == "https" else 80)
        except ValueError:
            raise RemoteError("Enter a valid http(s) URL.")
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise RemoteError("Enter a valid http(s) URL.")
        _check_host(parts.hostname, port)
        try:
            res = requests.get(
                url, stream=True, allow_redirects=False, timeout=(10, 30),
                headers={"User-Agent": "flbooru/1.0",
                         "Accept": "image/*,video/*;q=0.9,*/*;q=0.5"},
            )
        except requests.RequestException:
            raise RemoteError("Could not download that URL.")
        if res.status_code in (301, 302, 303, 307, 308) and res.headers.get("Location"):
            url = urljoin(url, res.headers["Location"])
            res.close()
            continue
        if res.status_code != 200:
            res.close()
            raise RemoteError(f"The server answered with HTTP {res.status_code}.")
        return res, url
    raise RemoteError("Too many redirects.")


def _identify(path, url, content_type):
    """Returns (media_type, extension) based on the downloaded content."""
    fmt = None
    try:
        with Image.open(path) as im:
            fmt = im.format
            im.verify()
    except Exception:          # not an image Pillow can read
        fmt = None
    if fmt is not None:
        if fmt not in PIL_EXTS:
            raise RemoteError("That image format is not supported.")
        return "image", PIL_EXTS[fmt]
    ext = os.path.splitext(urlsplit(url).path)[1].lower()
    if ext not in mediautil.VIDEO_EXTS:
        ext = VIDEO_MIME_EXTS.get(content_type)
    if ext is None:
        raise RemoteError(UNSUPPORTED)
    try:
        mediautil._probe_video(path)
    except Exception:
        raise RemoteError(UNSUPPORTED)
    return "video", ext


def _display_name(url, ext):
    base = os.path.basename(unquote(urlsplit(url).path))
    stem = os.path.splitext(secure_filename(base))[0] or "download"
    return f"{stem[:100]}{ext}"


def fetch(url):
    """Downloads `url` into the cache and returns the pending item:
    {token, url, media_type, ext, name, path}. Raises RemoteError."""
    url = (url or "").strip()
    if not url or len(url) > 2000:
        raise RemoteError("Enter a valid http(s) URL.")
    _cleanup_stale()
    max_mb = current_app.config["URL_UPLOAD_MAX_MB"]
    max_bytes = max_mb * 1024 * 1024
    too_large = f"That file is larger than the {max_mb} MB limit."
    res, final_url = _open(url)
    token = uuid.uuid4().hex
    tmp = os.path.join(_cache_dir(), f"url_{token}.part")
    deadline = time.monotonic() + DOWNLOAD_DEADLINE
    try:
        with res:
            declared = res.headers.get("Content-Length", "")
            if declared.isdigit() and int(declared) > max_bytes:
                raise RemoteError(too_large)
            content_type = res.headers.get("Content-Type", "").split(";")[0].strip().lower()
            size = 0
            with open(tmp, "wb") as fh:
                for chunk in res.iter_content(256 * 1024):
                    size += len(chunk)
                    if size > max_bytes:
                        raise RemoteError(too_large)
                    if time.monotonic() > deadline:
                        raise RemoteError("The download took too long.")
                    fh.write(chunk)
        if not size:
            raise RemoteError("That URL returned an empty file.")
        media_type, ext = _identify(tmp, final_url, content_type)
    except RemoteError:
        _remove(tmp)
        raise
    except (requests.RequestException, OSError):
        _remove(tmp)
        raise RemoteError("The download failed.")
    path = os.path.join(_cache_dir(), f"url_{token}{ext}")
    os.replace(tmp, path)
    item = {
        "token": token, "url": url, "media_type": media_type, "ext": ext,
        "name": _display_name(final_url, ext), "user_id": current_user.id,
    }
    with open(_meta_path(token), "w", encoding="utf-8") as fh:
        json.dump(item, fh)
    item["path"] = path
    return item


# ---------------------------------------------------------------- pending items
def get_pending(token):
    """The current user's pending download for `token`, or None."""
    if not TOKEN_RE.match(token or ""):
        return None
    try:
        with open(_meta_path(token), encoding="utf-8") as fh:
            item = json.load(fh)
    except (OSError, ValueError):
        return None
    if item.get("user_id") != current_user.id:
        return None
    item["path"] = os.path.join(_cache_dir(), f"url_{token}{item['ext']}")
    if not os.path.exists(item["path"]):
        return None
    return item


def discard(token):
    """Deletes a pending download (only if it belongs to the current user)."""
    if not TOKEN_RE.match(token or ""):
        return
    try:
        with open(_meta_path(token), encoding="utf-8") as fh:
            if json.load(fh).get("user_id") != current_user.id:
                return
    except (OSError, ValueError):
        return
    for path in glob.glob(os.path.join(_cache_dir(), f"url_{token}*")):
        _remove(path)
