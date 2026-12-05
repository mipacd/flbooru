"""Image generation with a Stable Diffusion (AUTOMATIC1111-compatible) API.
Flow:
  1. The browser calls /api/generate once per requested image (sequentially),
     so each image can appear as soon as it finishes.
  2. Each result is decoded, re-encoded as PNG, and parked in the cache folder
     as a "pending" generation tracked per-session.
  3. The user edits each card's tags, rejects unwanted cards, and then calls
     /api/generate/save with the remaining items to promote them into posts.
"""
import base64
import binascii
import io
import os
import re
import uuid
import requests
from flask import (Blueprint, abort, current_app, jsonify, render_template,
                   request, send_from_directory, session, url_for)
from flask_login import current_user, login_required
from PIL import Image, UnidentifiedImageError
from sqlalchemy.exc import IntegrityError
from . import media as mediautil
from . import prefs
from .main import _sidebar_tags, parse_tags, visibility_filter
from .tagging import get_or_create_tags
from .models import Media, Preset, db
bp = Blueprint("generate", __name__)
PENDING_KEY = "pending_generations"   # session list of generation ids
MAX_PENDING = 50                      # un-saved images kept per session
MAX_BATCH = 10                        # images per "Generate" press
ID_RE = re.compile(r"^[0-9a-f]{32}$")
LORA_NAME_RE = re.compile(r"^[^<>:,]{1,128}$")
# ---------------------------------------------------------------- helpers
def _enabled_or_404():
    if not current_app.config["SD_ENABLED"]:
        abort(404)
def _pending_path(gen_id):
    return os.path.join(current_app.config["CACHE_FOLDER"], f"gen_{gen_id}.png")
def _valid_id(gen_id):
    """A generation id is only usable if it's well formed and owned by this session."""
    if not ID_RE.match(gen_id or "") or gen_id not in session.get(PENDING_KEY, []):
        return None
    return gen_id
def _remember(gen_id):
    """Track a new pending generation, discarding (and deleting) the oldest."""
    pending = [p for p in session.get(PENDING_KEY, []) if p != gen_id]
    pending.append(gen_id)
    for old in pending[:-MAX_PENDING]:
        _delete_file(old)
    session[PENDING_KEY] = pending[-MAX_PENDING:]
def _delete_file(gen_id):
    try:
        os.remove(_pending_path(gen_id))
    except OSError:
        pass
def _discard(gen_id):
    _delete_file(gen_id)
    session[PENDING_KEY] = [p for p in session.get(PENDING_KEY, []) if p != gen_id]
def _dimension(raw, default):
    """Clamp a requested dimension to a sane, model-friendly value."""
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = default
    value = max(64, min(value, current_app.config["SD_MAX_DIMENSION"]))
    return value - (value % 8)  # SD works in multiples of 8
def _prompt_from_tags(names):
    """Tags are stored with underscores; prompts read better with spaces."""
    return ", ".join(name.replace("_", " ") for name in names)
def _error_from_response(res):
    """Turn an API error body (including the FastAPI 422 shape) into a message."""
    try:
        data = res.json()
    except ValueError:
        return f"Image generation failed (HTTP {res.status_code})."
    detail = data.get("detail") if isinstance(data, dict) else None
    if isinstance(detail, str) and detail.strip():
        return detail
    if isinstance(detail, list):
        parts = []
        for entry in detail:
            if not isinstance(entry, dict):
                continue
            loc = ".".join(str(p) for p in entry.get("loc", []) if p != "body")
            msg = entry.get("msg") or entry.get("type") or "invalid value"
            parts.append(f"{loc}: {msg}" if loc else msg)
        if parts:
            return "Invalid request: " + "; ".join(parts)
    return f"Image generation failed (HTTP {res.status_code})."

def _promote(gen_id, names):
    """Turn a pending generation into a Media row. Returns (media, error)."""
    path = _pending_path(gen_id)
    if not os.path.exists(path):
        return None, "The image is no longer available."
    if not names:
        return None, "Add at least one tag before saving."
    with open(path, "rb") as fh:
        data = fh.read()
    phash = None
    if current_app.config["DUPLICATE_DETECTION_ENABLED"]:
        phash = mediautil.safe_dhash(io.BytesIO(data))
        if phash is not None:
            match = mediautil.find_duplicate(
                phash, mediautil.known_hashes(), current_app.config["DUPLICATE_THRESHOLD"])
            if match is not None:
                _discard(gen_id)
                return None, f"Duplicate of existing item {match}; not saved."
    info = mediautil.save_bytes(data, ext=".png")
    media = Media(
        stored_name=info["stored_name"],
        original_name=f"generated_{gen_id[:8]}.png",
        media_type="image",
        mime_type=info["mime_type"],
        width=info["width"],
        height=info["height"],
        phash=mediautil.to_signed(phash) if phash is not None else None,
        user=current_user_obj(),
        tags=get_or_create_tags(names),
    )
    db.session.add(media)
    db.session.commit()
    _discard(gen_id)
    return media, None

def _preset_ids(raw):
    """Accepts a list of ids from the client and keeps only integers."""
    if not isinstance(raw, list):
        return []
    ids = []
    for x in raw[:50]:
        if isinstance(x, int) or (isinstance(x, str) and x.isdigit()):
            ids.append(int(x))
    return ids

def _clean_loras(raw):
    """Normalizes a Lora name list (or comma-separated string) from any source."""
    if isinstance(raw, str):
        raw = raw.split(",")
    if not isinstance(raw, list):
        return []
    out = []
    for item in raw:
        name = str(item).strip()
        if name and LORA_NAME_RE.match(name) and name not in out:
            out.append(name)
    return out[:20]

def _compose(input_names, preset_ids, lora_names):
    """Returns (prompt_names, card_names, loras), all deduplicated.
    Presets contribute tags to the prompt (and to cards when add_to_cards is
    on) and may also contribute Loras. Loras never reach the card tags."""
    presets = []
    if preset_ids:
        presets = (Preset.query
                   .filter(Preset.user_id == current_user.id, Preset.id.in_(preset_ids))
                   .order_by(Preset.id)
                   .all())
    prompt_names = list(dict.fromkeys(input_names))
    card_names = list(dict.fromkeys(input_names))
    loras = list(dict.fromkeys(lora_names))
    for p in presets:
        extra = parse_tags(p.tags)
        prompt_names = list(dict.fromkeys(prompt_names + extra))
        if p.add_to_cards:
            card_names = list(dict.fromkeys(card_names + extra))
        loras = list(dict.fromkeys(loras + _clean_loras(p.loras)))
    return prompt_names, card_names, loras

def _prompt_text(names, loras):
    """Tags first, then the Lora activation tags."""
    weight = f"{current_app.config['SD_LORA_WEIGHT']:g}"
    parts = []
    if names:
        parts.append(_prompt_from_tags(names))
    parts.extend(f"<lora:{name}:{weight}>" for name in loras)
    return ", ".join(parts)

def current_user_obj():
    from flask_login import current_user
    return current_user
# ---------------------------------------------------------------- routes
@bp.route("/generate")
@login_required
def generate_page():
    _enabled_or_404()
    cfg = current_app.config
    prefill = ", ".join(parse_tags(request.args.get("tags", "")))
    return render_template(
        "generate.html",
        default_width=cfg["SD_DEFAULT_WIDTH"],
        default_height=cfg["SD_DEFAULT_HEIGHT"],
        max_dimension=cfg["SD_MAX_DIMENSION"],
        max_batch=MAX_BATCH,
        prefill_tags=prefill,
    )

@bp.route("/api/generate", methods=["POST"])
@login_required
def api_generate():
    """Generates ONE image with the Stable Diffusion API and parks it for review."""
    _enabled_or_404()
    cfg = current_app.config
    data = request.get_json(silent=True) or {}
    input_names = parse_tags(data.get("tags", "") or "")
    prompt_names, card_names, loras = _compose(
        input_names, _preset_ids(data.get("presets")), _clean_loras(data.get("loras")))
    if not prompt_names and not loras:
        return jsonify({"error": "Enter at least one tag, a preset, or a Lora."}), 400
    width = _dimension(data.get("width"), cfg["SD_DEFAULT_WIDTH"])
    height = _dimension(data.get("height"), cfg["SD_DEFAULT_HEIGHT"])
    payload = {
        "prompt": _prompt_text(prompt_names, loras),
        "negative_prompt": cfg["SD_NEGATIVE_PROMPT"],
        "steps": cfg["SD_STEPS"],
        "cfg_scale": cfg["SD_CFG_SCALE"],
        "sampler_name": cfg["SD_SAMPLER_NAME"],
        "scheduler": cfg["SD_SCHEDULER"],
        "width": width,
        "height": height,
        "batch_size": 1,
        "n_iter": 1,
    }
    try:
        res = requests.post(f"{cfg['SD_API_URL']}/sdapi/v1/txt2img",
                            json=payload, timeout=cfg["SD_TIMEOUT"])
    except requests.Timeout:
        return jsonify({"error": "The image generation server timed out."}), 504
    except requests.RequestException:
        current_app.logger.exception("Stable Diffusion request failed")
        return jsonify({"error": "Could not reach the image generation server."}), 502
    if res.status_code != 200:
        return jsonify({"error": _error_from_response(res)}), 502
    try:
        body = res.json()
        images = body.get("images") or []
        raw = base64.b64decode(images[0].split(",", 1)[-1])
    except (ValueError, AttributeError, IndexError, binascii.Error):
        return jsonify({"error": "The image generation server returned an unreadable response."}), 502
    try:
        with Image.open(io.BytesIO(raw)) as im:
            im = im.convert("RGB")
            out = io.BytesIO()
            im.save(out, format="PNG")
            img_width, img_height = im.size
    except (UnidentifiedImageError, OSError):
        return jsonify({"error": "The generated image could not be decoded."}), 502
    gen_id = uuid.uuid4().hex
    with open(_pending_path(gen_id), "wb") as fh:
        fh.write(out.getvalue())
    _remember(gen_id)
    return jsonify({
        "id": gen_id,
        "url": url_for("generate.preview", gen_id=gen_id),
        "width": img_width,
        "height": img_height,
        "card_tags": ", ".join(card_names),
    })

@bp.route("/api/generate/cancel", methods=["POST"])
@login_required
def api_cancel():
    """Asks the SD server to stop the in-progress generation (A1111-compatible
    /sdapi/v1/interrupt). The browser aborts its own pending request separately."""
    _enabled_or_404()
    try:
        requests.post(f"{current_app.config['SD_API_URL']}/sdapi/v1/interrupt", timeout=10)
    except requests.RequestException:
        return jsonify({"ok": False, "error": "Could not reach the image generation server."}), 502
    return jsonify({"ok": True})
@bp.route("/generate/preview/<gen_id>")
@login_required
def preview(gen_id):
    """Serves a not-yet-saved generation (only to the session that made it)."""
    _enabled_or_404()
    if _valid_id(gen_id) is None or not os.path.exists(_pending_path(gen_id)):
        abort(404)
    return send_from_directory(current_app.config["CACHE_FOLDER"],
                               f"gen_{gen_id}.png", mimetype="image/png")
@bp.route("/api/generate/<gen_id>/discard", methods=["POST"])
@login_required
def api_discard(gen_id):
    """Rejects a pending generation and deletes its file."""
    _enabled_or_404()
    if _valid_id(gen_id) is None:
        abort(404)
    _discard(gen_id)
    return jsonify({"ok": True})

@bp.route("/api/generate/save", methods=["POST"])
@login_required
def api_save():
    """Promotes several pending generations into posts, each with its own tags."""
    _enabled_or_404()
    items = (request.get_json(silent=True) or {}).get("items")
    if not isinstance(items, list) or not items:
        return jsonify({"error": "Nothing to save."}), 400
    results = []
    for entry in items[:MAX_PENDING]:
        if not isinstance(entry, dict):
            continue
        raw_id = str(entry.get("id") or "")
        gen_id = _valid_id(raw_id)
        if gen_id is None:
            results.append({"id": raw_id, "error": "The image is no longer available."})
            continue
        media, error = _promote(gen_id, parse_tags(entry.get("tags") or ""))
        if media is not None:
            results.append({"id": gen_id, "media_id": media.id})
        else:
            results.append({"id": gen_id, "error": error})
    saved_ids = [r["media_id"] for r in results if "media_id" in r]
    if len(saved_ids) == 1:
        view_url = url_for("main.item", media_id=saved_ids[0])
    elif saved_ids:
        view_url = url_for("generate.added", ids=",".join(str(i) for i in saved_ids))
    else:
        view_url = None
    return jsonify({"results": results, "view_url": view_url})

@bp.route("/generate/added")
@login_required
def added():
    """Grid view (same look as search results) of items just added."""
    raw = request.args.get("ids", "")
    ids = list(dict.fromkeys(
        int(p) for p in raw.split(",") if p.strip().isdigit()
    ))[:100]
    rows = Media.query.filter(Media.id.in_(ids), visibility_filter()).all()
    by_id = {m.id: m for m in rows}
    items = [by_id[i] for i in ids if i in by_id]
    return render_template(
        "index.html",
        items=items,
        tags=_sidebar_tags(media_ids=ids),
        active_tag=None,
        search_query="",
        search_error=None,
        page_size="all",          # not "infinite", so no infinite-scroll loading
        pagination=None,
        has_more=False,
        pack_thumbnails=prefs.get_pref("pack_thumbnails"),
        favorites=False,
        base_endpoint="main.index",
        heading="Newly added",
    )

# ---------------------------------------------------------------- presets
def _own_preset(preset_id):
    preset = Preset.query.filter_by(id=preset_id, user_id=current_user.id).first()
    if preset is None:
        abort(404)
    return preset

def _preset_json(p):
    return {"id": p.id, "name": p.name, "tags": parse_tags(p.tags),
            "loras": _clean_loras(p.loras), "add_to_cards": p.add_to_cards}

def _read_preset_fields(data):
    """Validates a preset payload. Returns (fields, error)."""
    name = str(data.get("name") or "").strip()
    if not name:
        return None, "Please give the preset a name."
    tags = data.get("tags")
    if isinstance(tags, list):
        tags = ", ".join(str(t) for t in tags)
    names = parse_tags(str(tags or ""))
    loras = _clean_loras(data.get("loras"))
    if not names and not loras:
        return None, "A preset needs at least one tag or Lora."
    return {
        "name": name[:64],
        "tags": ", ".join(names),
        "loras": ", ".join(loras),
        "add_to_cards": bool(data.get("add_to_cards")),
    }, None

@bp.route("/api/presets")
@login_required
def api_presets_list():
    _enabled_or_404()
    rows = Preset.query.filter_by(user_id=current_user.id).order_by(Preset.name).all()
    return jsonify({"presets": [_preset_json(p) for p in rows]})

@bp.route("/api/presets", methods=["POST"])
@login_required
def api_presets_create():
    _enabled_or_404()
    fields, error = _read_preset_fields(request.get_json(silent=True) or {})
    if error:
        return jsonify({"error": error}), 400
    preset = Preset(user_id=current_user.id, **fields)
    db.session.add(preset)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return jsonify({"error": "You already have a preset with that name."}), 409
    return jsonify({"preset": _preset_json(preset)}), 201

@bp.route("/api/presets/<int:preset_id>", methods=["PUT"])
@login_required
def api_presets_update(preset_id):
    _enabled_or_404()
    preset = _own_preset(preset_id)
    fields, error = _read_preset_fields(request.get_json(silent=True) or {})
    if error:
        return jsonify({"error": error}), 400
    preset.name = fields["name"]
    preset.tags = fields["tags"]
    preset.loras = fields["loras"]
    preset.add_to_cards = fields["add_to_cards"]
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return jsonify({"error": "You already have a preset with that name."}), 409
    return jsonify({"preset": _preset_json(preset)})

@bp.route("/api/presets/<int:preset_id>", methods=["DELETE"])
@login_required
def api_presets_delete(preset_id):
    _enabled_or_404()
    db.session.delete(_own_preset(preset_id))
    db.session.commit()
    return jsonify({"ok": True})

# ---------------------------------------------------------------- loras
def _lora_suggestions(entry, limit):
    """Top tags from metadata.ss_tag_frequency, summed across its datasets."""
    meta = entry.get("metadata") or {}
    freq = meta.get("ss_tag_frequency") or {}
    if not isinstance(freq, dict):
        return []
    totals = {}
    for group in freq.values():
        if not isinstance(group, dict):
            continue
        for tag, count in group.items():
            name = str(tag).strip().lower()
            if not name:
                continue
            try:
                value = int(count)
            except (TypeError, ValueError):
                value = 0
            totals[name] = totals.get(name, 0) + value
    ranked = sorted(totals.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]
    return [name for name, _ in ranked]

def _fetch_loras(refresh=False):
    """Returns the Lora list from the SD server, optionally refreshing first."""
    cfg = current_app.config
    base = cfg["SD_API_URL"]
    if refresh:
        requests.post(f"{base}/sdapi/v1/refresh-loras", timeout=60).raise_for_status()
    res = requests.get(f"{base}/sdapi/v1/loras", timeout=60)
    res.raise_for_status()
    body = res.json()
    if not isinstance(body, list):
        return []
    limit = cfg["SD_LORA_TAG_SUGGESTIONS"]
    loras = []
    for entry in body:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name") or "").strip()
        if not name or not LORA_NAME_RE.match(name):
            continue
        loras.append({"name": name, "tags": _lora_suggestions(entry, limit)})
    loras.sort(key=lambda l: l["name"].lower())
    return loras

def _loras_response(refresh):
    try:
        return jsonify({"loras": _fetch_loras(refresh)})
    except requests.RequestException:
        current_app.logger.exception("Lora listing failed")
        return jsonify({"error": "Could not reach the image generation server."}), 502
    except ValueError:
        return jsonify({"error": "The image generation server returned an unreadable Lora list."}), 502
    
@bp.route("/api/loras")
@login_required
def api_loras():
    _enabled_or_404()
    return _loras_response(refresh=False)
@bp.route("/api/loras/refresh", methods=["POST"])

@login_required
def api_loras_refresh():
    _enabled_or_404()
    return _loras_response(refresh=True)