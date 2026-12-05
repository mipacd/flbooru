"""Tag helpers shared by uploads, generation and the tag edit page: name
normalization, lookup/creation, pruning, and associated tags (implications).
An association is one-directional: if "cat" implies "animal", files tagged
"cat" also get "animal", but not the other way round. Implications are
followed transitively (cat -> animal -> living_thing)."""
from flask_login import current_user
from sqlalchemy import literal, select
from .models import Tag, db, media_tags

def parse_tags(raw):
    """Split a comma-separated string into unique, normalized tag names."""
    names = []
    for part in raw.split(","):
        name = part.strip().lower()
        if name and name not in names:
            names.append(name[:64])
    return names

def get_or_create_tag(name):
    tag = Tag.query.filter_by(name=name).first()
    if tag is None:
        tag = Tag(name=name)
        db.session.add(tag)
    return tag

def can_edit_tags():
    """Tags are shared by everyone, so only admins may rename, categorize,
    or associate them."""
    return current_user.is_authenticated and current_user.is_admin

def implied_closure(tag):
    """Every tag reachable from `tag` through associations (transitively),
    excluding `tag` itself. Safe against loops."""
    seen = {tag.id}
    out = []
    stack = list(tag.implies)
    while stack:
        t = stack.pop()
        if t.id in seen:
            continue
        seen.add(t.id)
        out.append(t)
        stack.extend(t.implies)
    return out
def get_or_create_tags(names):
    """Tag rows for `names` plus every tag they imply, without duplicates.
    Use this wherever tags are assigned to media."""
    result = {}
    for name in names:
        tag = get_or_create_tag(name)
        result.setdefault(tag.name, tag)
        for implied in implied_closure(tag):
            result.setdefault(implied.name, implied)
    return list(result.values())
def apply_implications_to_existing(tag):
    """Adds every tag implied by `tag` to all media that already carry `tag`.
    Runs as set-based INSERT ... SELECT statements so it scales to large tags.
    Returns the number of (media, tag) links that were added."""
    added = 0
    for implied in implied_closure(tag):
        already = select(media_tags.c.media_id).where(media_tags.c.tag_id == implied.id)
        missing = (
            select(media_tags.c.media_id, literal(implied.id, db.Integer))
            .where(media_tags.c.tag_id == tag.id)
            .where(media_tags.c.media_id.not_in(already))
        )
        result = db.session.execute(
            media_tags.insert().from_select(["media_id", "tag_id"], missing))
        added += result.rowcount or 0
    return added
def prune_orphan_tags():
    """Delete unused tags, except those carrying metadata worth keeping
    (a category or an association in either direction)."""
    (Tag.query
        .filter(~Tag.media.any(),
                Tag.category_id.is_(None),
                ~Tag.implies.any(),
                ~Tag.implied_by.any())
        .delete(synchronize_session=False))