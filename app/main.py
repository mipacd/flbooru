from flask import (Blueprint, render_template, request, redirect, url_for, flash,
                   current_app, send_from_directory, send_file, abort, jsonify)
from flask_login import login_required, current_user
from sqlalchemy import func, true
from sqlalchemy.exc import IntegrityError
from werkzeug.utils import secure_filename
from . import media as mediautil
from .models import db, Media, Tag, TagCategory, media_tags, Favorite
from .search import build_search_condition, SearchSyntaxError, TOKEN_RE
from .tagging import (parse_tags, get_or_create_tag, get_or_create_tags,  # noqa: F401
                      prune_orphan_tags, can_edit_tags)
from . import autotag
from . import prefs
import mimetypes
from . import remote

import os
import uuid

PAGE_SIZE_CHOICES = ["25", "50", "75", "100", "infinite"]
DEFAULT_PAGE_SIZE = "25"
INFINITE_CHUNK = 30

bp = Blueprint("main", __name__)

def get_page_size():
    value = prefs.get_pref("per_page")
    return value if value in PAGE_SIZE_CHOICES else DEFAULT_PAGE_SIZE

def _sidebar_tags(favorites_only=False, media_ids=None):
    hidden = hidden_tag_names()
    query = (
        db.session.query(Tag.name,
                         TagCategory.color.label("color"),
                         func.count(media_tags.c.media_id).label("media_count"))
        .join(media_tags, Tag.id == media_tags.c.tag_id)
        .join(Media, Media.id == media_tags.c.media_id)
        .outerjoin(TagCategory, TagCategory.id == Tag.category_id)
        .filter(visibility_filter())
        .filter(Tag.name.notin_(hidden))
    )
    if favorites_only:
        query = (query.join(Favorite, Favorite.media_id == Media.id)
                      .filter(Favorite.user_id == current_user.id))
    if media_ids is not None:
        query = query.filter(Media.id.in_(media_ids))
    return (
        query.group_by(Tag.id, Tag.name, TagCategory.color)
        .order_by(func.max(Media.uploaded_at).desc())
        .limit(30)
        .all()
    )

def _autotag_or_404():
    if not current_app.config["AUTOTAG_ENABLED"]:
        abort(404)

@bp.route("/api/suggest-tags", methods=["POST"])
@login_required
def api_suggest_tags_upload():
    """Suggest tags for a not-yet-saved file or previewed URL (upload page)."""
    _autotag_or_404()
    token = request.form.get("url_token", "")
    if token:
        item = remote.get_pending(token)
        if item is None:
            return jsonify({"error": "The preview expired. Click Preview again."}), 400
        if item["media_type"] != "image":
            return jsonify({"error": "Auto-tagging only supports images"}), 400
        try:
            tags = autotag.suggest_tags(item["path"])
        except Exception:
            current_app.logger.exception("Auto-tagging failed")
            return jsonify({"error": "Auto-tagging failed"}), 500
        return jsonify({"tags": tags})
    f = request.files.get("file")
    if not f or not f.filename:
        return jsonify({"error": "No file provided"}), 400
    if mediautil.detect_type(f.filename) != "image":
        return jsonify({"error": "Auto-tagging only supports images"}), 400
    tmp_path = os.path.join(current_app.config["CACHE_FOLDER"], f"suggest_{uuid.uuid4().hex}.tmp")
    f.save(tmp_path)
    try:
        tags = autotag.suggest_tags(tmp_path)
    except Exception:
        current_app.logger.exception("Auto-tagging failed")
        return jsonify({"error": "Auto-tagging failed"}), 500
    finally:
        try:
            os.remove(tmp_path)
        except FileNotFoundError:
            pass
    return jsonify({"tags": tags})

@bp.route("/media/<int:media_id>/suggest-tags")
@login_required
def suggest_tags_existing(media_id):
    """Suggest tags for an already-uploaded image (used on the edit-tags panel)."""
    _autotag_or_404()
    media = _editable_media_or_403(media_id)
    if media.media_type != "image":
        return jsonify({"error": "Auto-tagging only supports images"}), 400
    path = os.path.join(current_app.config["UPLOAD_FOLDER"], media.stored_name)
    try:
        tags = autotag.suggest_tags(path)
    except Exception:
        current_app.logger.exception("Auto-tagging failed")
        return jsonify({"error": "Auto-tagging failed"}), 500
    return jsonify({"tags": tags})

@bp.route("/upload", methods=["GET", "POST"])
@login_required
def upload():
    if request.method == "POST":
        files = [f for f in request.files.getlist("file") if f and f.filename]
        url_text = request.form.get("url", "").strip()
        url_token = request.form.get("url_token", "").strip()
        has_url = bool(url_text or url_token)
        if not files and not has_url:
            flash("Please choose at least one file or enter a URL.")
            return redirect(url_for("main.upload"))
        # Validate tags for every item before doing anything else
        per_file_tags, missing = [], []
        for i, f in enumerate(files):
            names = parse_tags(request.form.get(f"tags_{i}", ""))
            if not names:
                missing.append(f.filename)
            per_file_tags.append(names)
        url_tags = parse_tags(request.form.get("tags_url", "")) if has_url else []
        if has_url and not url_tags:
            missing.append(url_text or "the URL")
        if missing:
            flash(f"{len(missing)} file(s) are missing tags: {', '.join(missing)}")
            return redirect(url_for("main.upload"))
        # The URL was normally downloaded by "Preview"; fetch it now otherwise.
        remote_item, url_problem = None, None
        if has_url:
            remote_item = remote.get_pending(url_token)
            if remote_item is None and url_text:
                try:
                    remote_item = remote.fetch(url_text)
                except remote.RemoteError as exc:
                    url_problem = f"{url_text}: {exc}"
            elif remote_item is None:
                url_problem = "The URL preview expired. Please preview it again."
        # Phase 1: decide what to accept (no uploads-folder or database writes yet)
        dedupe = current_app.config["DUPLICATE_DETECTION_ENABLED"]
        threshold = current_app.config["DUPLICATE_THRESHOLD"]
        known = mediautil.known_hashes() if dedupe else []
        accepted, duplicates, unsupported = [], [], []

        def duplicate_of(match):
            return f"existing item {match}" if match.startswith("#") else f"{match} in this upload"

        for f, tag_names in zip(files, per_file_tags):
            media_type = mediautil.detect_type(f.filename)
            if media_type is None:
                unsupported.append(f.filename)
                continue
            phash = None
            if dedupe and media_type == "image":
                phash = mediautil.safe_dhash(f.stream)
                f.stream.seek(0)  # rewind so the file can be saved afterwards
                if phash is not None:
                    match = mediautil.find_duplicate(phash, known, threshold)
                    if match is not None:
                        duplicates.append(f"{f.filename} (duplicate of {duplicate_of(match)})")
                        continue
                    known.append((f.filename, phash))
            accepted.append((f, None, tag_names, media_type, phash))
        if remote_item is not None:
            phash = None
            if dedupe and remote_item["media_type"] == "image":
                phash = mediautil.safe_dhash(remote_item["path"])
                match = (mediautil.find_duplicate(phash, known, threshold)
                         if phash is not None else None)
                if match is not None:
                    duplicates.append(f"{remote_item['name']} (duplicate of {duplicate_of(match)})")
                    remote.discard(remote_item["token"])
                    remote_item = None
            if remote_item is not None:
                accepted.append((None, remote_item, url_tags, remote_item["media_type"], phash))
        # Phase 2: save accepted items
        saved_ids = []
        for f, item, tag_names, media_type, phash in accepted:
            if item is None:
                info = mediautil.save_upload(f, media_type)
                original_name = secure_filename(f.filename) or "file"
                source_url = None
            else:
                info = mediautil.save_file(item["path"], item["ext"], media_type)
                original_name = item["name"]
                source_url = item["url"]
            media = Media(
                stored_name=info["stored_name"],
                original_name=original_name,
                media_type=media_type,
                mime_type=info["mime_type"],
                width=info["width"],
                height=info["height"],
                phash=mediautil.to_signed(phash) if phash is not None else None,
                source_url=source_url,
                user=current_user,
                tags=get_or_create_tags(tag_names),
            )
            db.session.add(media)
            db.session.commit()
            saved_ids.append(media.id)
            if item is not None:
                remote.discard(item["token"])   # drops the sidecar; the file was moved
        # Phase 3: report results
        if saved_ids:
            flash(f"Uploaded {len(saved_ids)} file(s).")
        if duplicates:
            flash(f"Rejected {len(duplicates)} duplicate(s): " + "; ".join(duplicates), "warning")
        if unsupported:
            flash(f"Skipped unsupported file(s): {', '.join(unsupported)}", "warning")
        if url_problem:
            flash(url_problem, "warning")
        if saved_ids:
            return redirect(url_for("main.item", media_id=saved_ids[-1]))
        return redirect(url_for("main.upload"))
    return render_template("upload.html", autotag_enabled=current_app.config["AUTOTAG_ENABLED"])

@bp.route("/api/tags")
def api_tags():
    """Tag suggestions (with usage counts and category color) for autocomplete."""
    q = request.args.get("q", "").strip().lower()
    query = (
        db.session.query(Tag.name, TagCategory.color, func.count(media_tags.c.media_id))
        .outerjoin(media_tags, Tag.id == media_tags.c.tag_id)
        .outerjoin(TagCategory, TagCategory.id == Tag.category_id)
        .group_by(Tag.id, Tag.name, TagCategory.color)
    )
    if q:
        query = query.filter(Tag.name.like(f"{q}%"))
    rows = query.order_by(Tag.name).limit(10).all()
    results = {name: (count, color) for name, color, count in rows}
    if current_app.config["AUTOTAG_ENABLED"]:
        for name in autotag.vocabulary_tags():
            if name in results:
                continue
            if q and not name.startswith(q):
                continue
            results[name] = (0, None)
    items = sorted(results.items(), key=lambda kv: (-kv[1][0], kv[0]))[:10]
    return jsonify([{"name": name, "count": count, "color": color}
                    for name, (count, color) in items])

def _grouped_tags(tags):
    """[(category or None, [tags])] for the item panel: categories in
    alphabetical order, uncategorized tags last."""
    groups = {}
    for t in tags:
        groups.setdefault(t.category, []).append(t)
    named = sorted((c for c in groups if c is not None), key=lambda c: c.name.lower())
    result = [(c, groups[c]) for c in named]
    if None in groups:
        result.append((None, groups[None]))
    return result

@bp.route("/media/<int:media_id>")
def item(media_id):
    media = db.get_or_404(Media, media_id)
    upscale_heights = (
        mediautil.available_upscale_heights(media)
        if current_app.config["UPSCALE_ENABLED"] else []
    )
    is_favorite = (
        current_user.is_authenticated
        and Favorite.query.filter_by(user_id=current_user.id, media_id=media.id).first() is not None
    )
    return render_template(
        "item.html",
        m=media,
        tag_groups=_grouped_tags(media.tags),
        heights=mediautil.available_heights(media),
        upscale_heights=upscale_heights,
        output_width=mediautil.output_width,
        autotag_enabled=current_app.config["AUTOTAG_ENABLED"],
        is_favorite=is_favorite,
    )

@bp.route("/media/<int:media_id>/file")
def media_file(media_id):
    media = db.get_or_404(Media, media_id)
    return send_from_directory(current_app.config["UPLOAD_FOLDER"],
                               media.stored_name, mimetype=media.mime_type)
@bp.route("/media/<int:media_id>/thumb")
def thumb(media_id):
    media = db.get_or_404(Media, media_id)
    thumb_name = f"{media.stored_name.rsplit('.', 1)[0]}.jpg"
    return send_from_directory(current_app.config["THUMB_FOLDER"], thumb_name,
                               mimetype="image/jpeg")
@bp.route("/media/<int:media_id>/download/<res>")
def download(media_id, res):
    media = db.get_or_404(Media, media_id)
    if res == "original":
        return send_from_directory(current_app.config["UPLOAD_FOLDER"], media.stored_name,
                                   as_attachment=True, download_name=media.original_name,
                                   mimetype=media.mime_type)
    try:
        height = int(res)
    except ValueError:
        abort(404)
    if height not in mediautil.available_heights(media):
        abort(404)
    path = mediautil.get_variant(media, height)
    return send_file(path, as_attachment=True,
                     download_name=mediautil.download_name(media, height))

def _editable_media_or_403(media_id):
    media = db.get_or_404(Media, media_id)
    if not media.can_edit(current_user):
        abort(403)
    return media

@bp.route("/media/<int:media_id>/tags", methods=["POST"])
@login_required
def update_tags(media_id):
    media = _editable_media_or_403(media_id)
    media.tags = get_or_create_tags(parse_tags(request.form.get("tags", "")))
    db.session.commit()
    prune_orphan_tags()
    db.session.commit()
    flash("Tags updated.")
    return redirect(url_for("main.item", media_id=media.id))

@bp.route("/media/<int:media_id>/delete", methods=["POST"])
@login_required
def delete_media(media_id):
    media = _editable_media_or_403(media_id)
    db.session.delete(media)
    db.session.commit()
    prune_orphan_tags()
    db.session.commit()
    mediautil.delete_files(media)  # only remove files after the DB change succeeds
    flash("File deleted.")
    return redirect(url_for("main.index"))

@bp.route("/media/<int:media_id>/favorite", methods=["POST"])
@login_required
def add_favorite(media_id):
    db.get_or_404(Media, media_id)
    exists = Favorite.query.filter_by(user_id=current_user.id, media_id=media_id).first()
    if exists is None:
        db.session.add(Favorite(user_id=current_user.id, media_id=media_id))
        try:
            db.session.commit()
        except IntegrityError:  # double-submit race: already favorited
            db.session.rollback()
    return redirect(url_for("main.item", media_id=media_id))

@bp.route("/media/<int:media_id>/unfavorite", methods=["POST"])
@login_required
def remove_favorite(media_id):
    Favorite.query.filter_by(user_id=current_user.id, media_id=media_id).delete()
    db.session.commit()
    return redirect(url_for("main.item", media_id=media_id))

def hidden_tag_names():
    return prefs.get_pref("hidden_tags")

def visibility_filter():
    """Excludes any media carrying a tag the current user has hidden."""
    names = hidden_tag_names()
    if not names:
        return true()
    return ~Media.tags.any(Tag.name.in_(names))

def _base_query(active_tag, search_text, favorites_only=False):
    """Returns (query, error). `error` is set if `search_text` fails to parse.
    `favorites_only` must only be used by authenticated callers."""
    if favorites_only:
        query = (Media.query
                 .join(Favorite, Favorite.media_id == Media.id)
                 .filter(Favorite.user_id == current_user.id))
        order = Favorite.id.desc()
    else:
        query = Media.query
        order = Media.uploaded_at.desc()
    query = query.filter(visibility_filter())
    if search_text:
        try:
            condition = build_search_condition(search_text)
        except SearchSyntaxError as exc:
            return None, str(exc)
        query = query.filter(condition)
    elif active_tag:
        query = query.filter(Media.tags.any(Tag.name == active_tag))
    return query.order_by(order), None

def _single_tag_name(search_text):
    """The tag name if `search_text` is a plain single-tag query, else None.
    Operators, negation, parentheses and before:/after: filters don't count."""
    tokens = TOKEN_RE.findall(search_text)
    if len(tokens) != 1:
        return None
    tok = tokens[0]
    if tok.startswith('"') and tok.endswith('"') and len(tok) >= 2:
        tok = tok[1:-1]
    lower = tok.lower()
    if (not lower or lower in ("(", ")", "and", "or", "not")
            or tok.startswith("-") or lower.startswith(("before:", "after:"))):
        return None
    return lower

def _render_gallery(active_tag, search_text, favorites_only=False):
    query, error = _base_query(active_tag, search_text, favorites_only)
    page_size = get_page_size()
    pack_thumbnails = prefs.get_pref("pack_thumbnails")
    pagination = None
    has_more = False
    items = []
    if error:
        query = None
    elif page_size == "infinite":
        fetched = query.limit(INFINITE_CHUNK + 1).all()
        has_more = len(fetched) > INFINITE_CHUNK
        items = fetched[:INFINITE_CHUNK]
    else:
        per_page = int(page_size)
        page = max(request.args.get("page", 1, type=int) or 1, 1)
        total = query.count()
        total_pages = max((total + per_page - 1) // per_page, 1)
        page = min(page, total_pages)
        items = query.offset((page - 1) * per_page).limit(per_page).all()
        pagination = {"page": page, "total_pages": total_pages}
    # A single-tag view (sidebar click or one-term search) gets an "Edit tag" link.
    focus_name = active_tag or (_single_tag_name(search_text) if search_text else None)
    tag_obj = Tag.query.filter_by(name=focus_name).first() if focus_name else None
    return render_template(
        "index.html", items=items, tags=_sidebar_tags(favorites_only),
        active_tag=active_tag, search_query=search_text, search_error=error,
        page_size=page_size, pagination=pagination, has_more=has_more,
        pack_thumbnails=pack_thumbnails,
        favorites=favorites_only,
        base_endpoint="main.favorites" if favorites_only else "main.index",
        tag_obj=tag_obj, can_edit_tags=can_edit_tags(),
    )

@bp.route("/")
def index():
    active_tag = request.args.get("tag", "").strip().lower()
    return _render_gallery(active_tag, "")

@bp.route("/search")
def search():
    search_text = request.args.get("q", "").strip()
    return _render_gallery(None, search_text)

@bp.route("/favorites")
@login_required
def favorites():
    active_tag = request.args.get("tag", "").strip().lower()
    search_text = request.args.get("q", "").strip()
    return _render_gallery(active_tag, search_text, favorites_only=True)

def _media_json(m):
    return {
        "id": m.id,
        "item_url": url_for("main.item", media_id=m.id),
        "thumb_url": url_for("main.thumb", media_id=m.id),
        "is_video": m.media_type == "video",
        "tags": [{"name": t.name, "color": t.color} for t in m.tags],
        "ratio": m.height / m.width,  # height / width, used by the masonry layout
    }

@bp.route("/api/media")
def api_media():
    active_tag = request.args.get("tag", "").strip().lower() or None
    search_text = request.args.get("q", "").strip()
    chunk = max(request.args.get("chunk", 1, type=int) or 1, 1)
    favorites_only = request.args.get("favorites") == "1"
    if favorites_only and not current_user.is_authenticated:
        return jsonify({"items": [], "has_more": False})
    query, error = _base_query(active_tag, search_text, favorites_only)
    if error:
        return jsonify({"items": [], "has_more": False, "error": error})
    offset = chunk * INFINITE_CHUNK
    fetched = query.offset(offset).limit(INFINITE_CHUNK + 1).all()
    has_more = len(fetched) > INFINITE_CHUNK
    items = fetched[:INFINITE_CHUNK]
    return jsonify({"items": [_media_json(m) for m in items], "has_more": has_more})

@bp.route("/random")
def random_post():
    tag = request.args.get("tag", "").strip().lower() or None
    search_text = request.args.get("q", "").strip()
    favorites_only = request.args.get("favorites") == "1" and current_user.is_authenticated
    query, error = _base_query(tag, search_text, favorites_only)
    if error:
        flash(error, "warning")
        return redirect(url_for("main.index"))
    media = query.order_by(None).order_by(func.random()).first()
    if media is None:
        flash("No matching files found.", "warning")
        return redirect(request.referrer or url_for("main.index"))
    return redirect(url_for("main.item", media_id=media.id))

@bp.route("/media/<int:media_id>/upscale/<int:height>")
def upscale_download(media_id, height):
    media = db.get_or_404(Media, media_id)
    if not current_app.config["UPSCALE_ENABLED"]:
        abort(404)
    if height not in mediautil.available_upscale_heights(media):
        abort(404)
    try:
        path = mediautil.upscale_variant(media, height)
    except Exception:
        current_app.logger.exception("Upscaling failed for media %s at %sp", media_id, height)
        abort(500)
    return send_file(path, as_attachment=True,
                     download_name=mediautil.upscale_download_name(media, height))

@bp.route("/api/url-preview", methods=["POST"])
@login_required
def api_url_preview():
    """Downloads a URL for the upload page's preview and parks it as pending."""
    data = request.get_json(silent=True) or {}
    url = str(data.get("url") or "").strip()
    if not url:
        return jsonify({"error": "Enter a URL first."}), 400
    try:
        item = remote.fetch(url)
    except remote.RemoteError as exc:
        return jsonify({"error": str(exc)}), 400
    remote.discard(str(data.get("replace") or ""))   # the preview this one replaces
    return jsonify({
        "token": item["token"],
        "url": item["url"],
        "name": item["name"],
        "media_type": item["media_type"],
        "preview_url": url_for("main.url_preview_file", token=item["token"]),
    })


@bp.route("/upload/url-preview/<token>")
@login_required
def url_preview_file(token):
    """Serves a pending URL download (only to the user who fetched it)."""
    item = remote.get_pending(token)
    if item is None:
        abort(404)
    return send_file(item["path"],
                     mimetype=mimetypes.guess_type(item["path"])[0] or "application/octet-stream")