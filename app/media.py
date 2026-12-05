"""File processing: type detection, thumbnails, and resized downloads."""
import os
import mimetypes
import subprocess
import uuid
import glob
import cv2
import shutil
from flask import current_app
from PIL import Image, ImageOps, UnidentifiedImageError
from .models import db, Media

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}
VIDEO_EXTS = {".mp4", ".webm", ".mov", ".mkv", ".avi"}
RESOLUTIONS = [480, 720, 1080, 1440, 2160]
THUMB_SIZE = 400
HASH_SIZE = 8                   # 8x8 -> 64-bit hash
_MASK64 = (1 << 64) - 1

_sr_model = None  # (model name, scale, model), lazily loaded per worker process

def compute_dhash(fileobj):
    """Difference hash: a 64-bit perceptual fingerprint of the image content."""
    with Image.open(fileobj) as im:
        small = ImageOps.exif_transpose(im).convert("L")
        small = small.resize((HASH_SIZE + 1, HASH_SIZE), Image.LANCZOS)
        px = small.load()
    bits = 0
    for y in range(HASH_SIZE):
        for x in range(HASH_SIZE):
            bits = (bits << 1) | (px[x, y] > px[x + 1, y])
    return bits

def safe_dhash(fileobj):
    """Like compute_dhash, but returns None for files Pillow can't read."""
    try:
        return compute_dhash(fileobj)
    except (UnidentifiedImageError, OSError):
        return None
    
def hamming(a, b):
    return bin((a ^ b) & _MASK64).count("1")

def to_signed(h):
    """Convert an unsigned 64-bit hash to the signed range of a BIGINT column."""
    return h - (1 << 64) if h >= (1 << 63) else h

def known_hashes():
    """(reference, hash) for every stored image that has a fingerprint."""
    rows = db.session.query(Media.id, Media.phash).filter(Media.phash.isnot(None)).all()
    return [(f"#{mid}", h & _MASK64) for mid, h in rows]

def find_duplicate(phash, known, threshold):
    """Returns the reference of the first known hash within `threshold`, else None."""
    for ref, known_hash in known:
        if hamming(phash, known_hash) <= threshold:
            return ref
    return None

def detect_type(filename):
    ext = os.path.splitext(filename)[1].lower()
    if ext in IMAGE_EXTS:
        return "image"
    if ext in VIDEO_EXTS:
        return "video"
    return None
def available_heights(media):
    """Resolutions strictly smaller than the original (no upscaling)."""
    return [h for h in RESOLUTIONS if h < media.height]
def output_width(media, height):
    return round(media.width * height / media.height)
def thumb_path(stored_name):
    stem = os.path.splitext(stored_name)[0]
    return os.path.join(current_app.config["THUMB_FOLDER"], f"{stem}.jpg")
def _probe_video(path):
    cmd = ["ffprobe", "-v", "error", "-select_streams", "v:0",
           "-show_entries", "stream=width,height", "-of", "csv=p=0", path]
    out = subprocess.run(cmd, capture_output=True, text=True, check=True).stdout.strip()
    w, h = out.split(",")[:2]
    return int(w), int(h)
def _make_thumbnail(src, media_type, dest):
    if media_type == "image":
        with Image.open(src) as im:
            im = im.convert("RGB")
            im.thumbnail((THUMB_SIZE, THUMB_SIZE))
            im.save(dest, format="JPEG", quality=85)
    else:
        # Grab a frame at 1s; fall back to the first frame for very short clips
        for seek in ("1", "0"):
            result = subprocess.run(
                ["ffmpeg", "-y", "-ss", seek, "-i", src, "-frames:v", "1",
                 "-vf", f"scale={THUMB_SIZE}:-2", dest],
                capture_output=True,
            )
            if result.returncode == 0 and os.path.exists(dest):
                return

def save_file(src_path, ext, media_type):
    """Move an already-downloaded file (e.g. fetched from a URL) into the
    upload folder and return the same metadata shape as `save_upload`."""
    stored_name = f"{uuid.uuid4().hex}{ext}"
    path = os.path.join(current_app.config["UPLOAD_FOLDER"], stored_name)
    shutil.move(src_path, path)
    if media_type == "image":
        with Image.open(path) as im:
            width, height = im.size
    else:
        width, height = _probe_video(path)
    _make_thumbnail(path, media_type, thumb_path(stored_name))
    return {
        "stored_name": stored_name,
        "width": width,
        "height": height,
        "mime_type": mimetypes.guess_type(path)[0] or "application/octet-stream",
    }

def save_bytes(data, ext=".png", media_type="image"):
    """Save already-in-memory file bytes (e.g. an AI-generated image) into the
    upload folder and return the same metadata shape as `save_upload`."""
    stored_name = f"{uuid.uuid4().hex}{ext}"
    path = os.path.join(current_app.config["UPLOAD_FOLDER"], stored_name)
    with open(path, "wb") as fh:
        fh.write(data)
    if media_type == "image":
        with Image.open(path) as im:
            width, height = im.size
    else:
        width, height = _probe_video(path)
    _make_thumbnail(path, media_type, thumb_path(stored_name))
    return {
        "stored_name": stored_name,
        "width": width,
        "height": height,
        "mime_type": mimetypes.guess_type(path)[0] or "application/octet-stream",
    }

def save_upload(file_storage, media_type):
    """Save an uploaded file and return its metadata."""
    ext = os.path.splitext(file_storage.filename)[1].lower()
    stored_name = f"{uuid.uuid4().hex}{ext}"
    path = os.path.join(current_app.config["UPLOAD_FOLDER"], stored_name)
    file_storage.save(path)
    if media_type == "image":
        with Image.open(path) as im:
            width, height = im.size
    else:
        width, height = _probe_video(path)
    _make_thumbnail(path, media_type, thumb_path(stored_name))
    return {
        "stored_name": stored_name,
        "width": width,
        "height": height,
        "mime_type": mimetypes.guess_type(path)[0] or "application/octet-stream",
    }
def get_variant(media, height):
    """Return the path to a cached file resized to `height`, creating it if needed."""
    cache_dir = current_app.config["CACHE_FOLDER"]
    src = os.path.join(current_app.config["UPLOAD_FOLDER"], media.stored_name)
    stem, orig_ext = os.path.splitext(media.stored_name)
    ext = ".mp4" if media.media_type == "video" else orig_ext
    out = os.path.join(cache_dir, f"{stem}_{height}p{ext}")
    if os.path.exists(out):
        return out
    if media.media_type == "image":
        with Image.open(src) as im:
            fmt = im.format
            resized = im.resize((output_width(media, height), height), Image.LANCZOS)
            if fmt == "JPEG":
                resized = resized.convert("RGB")
            resized.save(out, format=fmt)
    else:
        subprocess.run(
            ["ffmpeg", "-y", "-i", src, "-vf", f"scale=-2:{height}",
             "-c:v", "libx264", "-crf", "23", "-preset", "veryfast",
             "-c:a", "aac", "-movflags", "+faststart", out],
            check=True, capture_output=True,
        )
    return out
def download_name(media, height):
    base = os.path.splitext(media.original_name)[0]
    ext = ".mp4" if media.media_type == "video" else os.path.splitext(media.stored_name)[1]
    return f"{base}_{height}p{ext}"
def delete_files(media):
    """Remove the original, thumbnail, and any cached resized variants."""
    upload_dir = current_app.config["UPLOAD_FOLDER"]
    stem = os.path.splitext(media.stored_name)[0]
    paths = [
        os.path.join(upload_dir, media.stored_name),
        thumb_path(media.stored_name),
        *glob.glob(os.path.join(current_app.config["CACHE_FOLDER"], f"{stem}_*")),
    ]
    for path in paths:
        try:
            os.remove(path)
        except FileNotFoundError:
            pass

def _load_super_res_model():
    global _sr_model
    model_name = current_app.config["UPSCALE_MODEL"]
    scale = current_app.config["UPSCALE_MODEL_SCALE"]
    if _sr_model is not None and _sr_model[:2] == (model_name, scale):
        return _sr_model[2]
    model_dir = current_app.config["UPSCALE_MODEL_DIR"]
    path = os.path.join(model_dir, f"{model_name.upper()}_x{scale}.pb")
    if not os.path.exists(path):
        raise RuntimeError(f"Super-resolution model not found: {path}")
    sr = cv2.dnn_superres.DnnSuperResImpl_create()
    sr.readModel(path)
    sr.setModel(model_name, scale)
    _sr_model = (model_name, scale, sr)
    return sr

def available_upscale_heights(media):
    """Resolutions above the original, up to ~2160p, that upscaling can offer."""
    if media.media_type != "image":
        return []
    if os.path.splitext(media.stored_name)[1].lower() == ".gif":
        return []  # animated GIFs aren't supported by this pipeline
    if media.height >= 2160:
        return []  # already 4K or larger
    return [h for h in RESOLUTIONS if h > media.height and h <= 2160]
def upscale_download_name(media, height):
    base = os.path.splitext(media.original_name)[0]
    ext = os.path.splitext(media.stored_name)[1]
    return f"{base}_{height}p_upscaled{ext}"
def upscale_variant(media, height):
    """Returns the path to a cached AI-upscaled image at `height`, creating it if needed."""
    cache_dir = current_app.config["CACHE_FOLDER"]
    src = os.path.join(current_app.config["UPLOAD_FOLDER"], media.stored_name)
    stem, ext = os.path.splitext(media.stored_name)
    model_tag = f"{current_app.config['UPSCALE_MODEL']}x{current_app.config['UPSCALE_MODEL_SCALE']}"
    out = os.path.join(cache_dir, f"{stem}_up{height}_{model_tag}{ext}")
    if os.path.exists(out):
        return out
    img = cv2.imread(src, cv2.IMREAD_COLOR)
    if img is None:
        raise RuntimeError(f"Could not read image for upscaling: {src}")
    sr = _load_super_res_model()
    upscaled = sr.upsample(img)
    # The model upscales by its fixed trained factor; resize to the exact
    # target height (preserving aspect ratio) as a finishing step.
    target_w = output_width(media, height)
    upscaled = cv2.resize(upscaled, (target_w, height), interpolation=cv2.INTER_LANCZOS4)
    if not cv2.imwrite(out, upscaled):
        raise RuntimeError(f"Failed to write upscaled image: {out}")
    return out