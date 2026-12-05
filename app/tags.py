"""Per-tag edit page: rename, category (shared text color), associated tags."""
import re
from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import login_required
from sqlalchemy import func, select
from . import tagging
from .models import HiddenTag, Tag, TagCategory, db, media_tags
bp = Blueprint("tags", __name__)
COLOR_RE = re.compile(r"^#[0-9a-f]{6}$")
DEFAULT_COLOR = "#2563eb"
def _editable_tag(tag_id):
    if not tagging.can_edit_tags():
        abort(403)
    return db.get_or_404(Tag, tag_id)
def _back(tag):
    return redirect(url_for("tags.edit_tag", tag_id=tag.id))
def _media_count(tag):
    return (db.session.query(func.count(media_tags.c.media_id))
            .filter(media_tags.c.tag_id == tag.id).scalar())
def _prune_empty_categories():
    TagCategory.query.filter(~TagCategory.tags.any()).delete(synchronize_session=False)
@bp.route("/tags/<int:tag_id>/edit")
@login_required
def edit_tag(tag_id):
    tag = _editable_tag(tag_id)
    return render_template(
        "tag_edit.html",
        tag=tag,
        media_count=_media_count(tag),
        categories=TagCategory.query.order_by(TagCategory.name).all(),
        implied_value=", ".join(t.name for t in tag.implies),
        default_color=DEFAULT_COLOR,
    )
# ---------------------------------------------------------------- rename
@bp.route("/tags/<int:tag_id>/rename", methods=["POST"])
@login_required
def rename_tag(tag_id):
    tag = _editable_tag(tag_id)
    names = tagging.parse_tags(request.form.get("name", ""))
    if len(names) != 1:
        flash("Enter a single new name for the tag.", "warning")
        return _back(tag)
    new_name = names[0]
    if new_name == tag.name:
        flash("The tag already has that name.")
        return _back(tag)
    if Tag.query.filter_by(name=new_name).first() is not None:
        flash(f'A tag named "{new_name}" already exists.', "warning")
        return _back(tag)
    old_name = tag.name
    tag.name = new_name
    # Users' hidden-tag lists store names, so follow the rename there too
    # (dropping the old row for anyone who already hides the new name).
    have_new = select(HiddenTag.user_id).where(HiddenTag.name == new_name)
    (HiddenTag.query
        .filter(HiddenTag.name == old_name, HiddenTag.user_id.in_(have_new))
        .delete(synchronize_session=False))
    (HiddenTag.query
        .filter(HiddenTag.name == old_name)
        .update({"name": new_name}, synchronize_session=False))
    db.session.commit()
    flash(f'Renamed "{old_name}" to "{new_name}" on every file.')
    return _back(tag)
# ---------------------------------------------------------------- category
@bp.route("/tags/<int:tag_id>/category", methods=["POST"])
@login_required
def update_category(tag_id):
    tag = _editable_tag(tag_id)
    new_name = request.form.get("new_category", "").strip()[:64]
    chosen = request.form.get("category", "")
    color = request.form.get("color", "").strip().lower()
    if new_name:
        category = TagCategory.query.filter(
            func.lower(TagCategory.name) == new_name.lower()).first()
        if category is None:
            category = TagCategory(name=new_name, color=DEFAULT_COLOR)
            db.session.add(category)
    elif chosen.isdigit():
        category = db.session.get(TagCategory, int(chosen))
        if category is None:
            flash("That category no longer exists.", "warning")
            return _back(tag)
    else:
        category = None
    if category is not None and COLOR_RE.match(color):
        category.color = color   # shared by every tag in the category
    tag.category = category
    db.session.commit()
    _prune_empty_categories()
    db.session.commit()
    if category is None:
        flash(f'"{tag.name}" no longer has a category.')
    else:
        flash(f'"{tag.name}" is now in the "{category.name}" category.')
    return _back(tag)
# ---------------------------------------------------------------- associations
@bp.route("/tags/<int:tag_id>/associations", methods=["POST"])
@login_required
def update_associations(tag_id):
    tag = _editable_tag(tag_id)
    names = [n for n in tagging.parse_tags(request.form.get("implied", "")) if n != tag.name]
    implied = []
    for name in names:
        other = tagging.get_or_create_tag(name)
        db.session.flush()
        # A loop (cat -> animal -> cat) would make the relationship two-way.
        if any(t.id == tag.id for t in tagging.implied_closure(other)):
            db.session.rollback()
            flash(f'Cannot associate "{name}": it already leads back to "{tag.name}", '
                  "which would create a loop.", "warning")
            return _back(tag)
        implied.append(other)
    tag.implies = implied
    db.session.commit()
    # Apply to files that already carry this tag.
    added = tagging.apply_implications_to_existing(tag)
    db.session.commit()
    tagging.prune_orphan_tags()
    db.session.commit()
    if implied:
        flash(f"Associations saved. {added} tag(s) were added to existing files.")
    else:
        flash("Associations cleared.")
    return _back(tag)