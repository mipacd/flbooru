from datetime import datetime, timezone
from flask_login import UserMixin
from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import generate_password_hash, check_password_hash
db = SQLAlchemy()
media_tags = db.Table(
    "media_tags",
    db.Column("media_id", db.Integer, db.ForeignKey("media.id", ondelete="CASCADE"), primary_key=True),
    db.Column("tag_id", db.Integer, db.ForeignKey("tag.id", ondelete="CASCADE"), primary_key=True),
)

class HiddenTag(db.Model):
    """A tag name the user doesn't want to see. Stored as plain text so that
    it doesn't depend on Tag rows (which are pruned when unused)."""
    user_id = db.Column(db.Integer, db.ForeignKey("user.id", ondelete="CASCADE"), primary_key=True)
    name = db.Column(db.String(64), primary_key=True)

class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    is_admin = db.Column(db.Boolean, nullable=False, default=False)
    dark_mode = db.Column(db.Boolean, nullable=False, default=False)
    per_page = db.Column(db.String(10), nullable=False, default="25")  # "25"/"50"/"75"/"100"/"infinite"
    pack_thumbnails = db.Column(db.Boolean, nullable=False, default=False)
    hidden_tags = db.relationship("HiddenTag", cascade="all, delete-orphan",
                                  passive_deletes=True)
    def set_password(self, password):
        self.password_hash = generate_password_hash(password)
    def check_password(self, password):
        return check_password_hash(self.password_hash, password)
    
tag_implications = db.Table(
    "tag_implications",
    db.Column("tag_id", db.Integer, db.ForeignKey("tag.id", ondelete="CASCADE"), primary_key=True),
    db.Column("implied_id", db.Integer, db.ForeignKey("tag.id", ondelete="CASCADE"), primary_key=True),
)
class TagCategory(db.Model):
    """A named group of tags that share a text color."""
    __tablename__ = "tag_category"
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(64), unique=True, nullable=False)
    color = db.Column(db.String(7), nullable=False, default="#2563eb")  # "#rrggbb"
    
class Tag(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(64), unique=True, nullable=False, index=True)
    category_id = db.Column(db.Integer, db.ForeignKey("tag_category.id", ondelete="SET NULL"),
                            nullable=True, index=True)
    category = db.relationship("TagCategory", backref=db.backref("tags", order_by="Tag.name"))
    # One-directional "associated tags": everything in `implies` is added to a
    # file whenever this tag is. `implied_by` is the reverse view (read-only use).
    implies = db.relationship(
        "Tag", secondary=tag_implications,
        primaryjoin=lambda: Tag.id == tag_implications.c.tag_id,
        secondaryjoin=lambda: Tag.id == tag_implications.c.implied_id,
        backref=db.backref("implied_by", order_by="Tag.name"),
        order_by="Tag.name",
    )
    @property
    def color(self):
        """Text color from the tag's category, or None if uncategorized."""
        return self.category.color if self.category else None

class Media(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    stored_name = db.Column(db.String(100), unique=True, nullable=False)
    original_name = db.Column(db.String(255), nullable=False)
    media_type = db.Column(db.String(10), nullable=False)  # "image" or "video"
    source_url = db.Column(db.Text, nullable=True)  # set for items added by URL
    mime_type = db.Column(db.String(100), nullable=False)
    width = db.Column(db.Integer, nullable=False)
    height = db.Column(db.Integer, nullable=False)
    phash = db.Column(db.BigInteger, nullable=True)  # perceptual hash; NULL for videos / legacy rows
    uploaded_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    user = db.relationship("User")
    tags = db.relationship("Tag", secondary=media_tags, backref="media", order_by=Tag.name)
    def can_edit(self, user):
        """Admins can edit anything; other users only their own posts."""
        return user.is_authenticated and (user.is_admin or self.user_id == user.id)

class Favorite(db.Model):
    """A media item a user has added to their Favorites. Ordered by id, so the
    most recently favorited item comes first."""
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id", ondelete="CASCADE"),
                        nullable=False, index=True)
    media_id = db.Column(db.Integer, db.ForeignKey("media.id", ondelete="CASCADE"),
                         nullable=False, index=True)
    __table_args__ = (
        db.UniqueConstraint("user_id", "media_id", name="uq_favorite_user_media"),
    )

class Preset(db.Model):
    """A named set of tags added to generation prompts. `tags` is a
    comma-separated list of normalized tag names."""
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id", ondelete="CASCADE"),
                        nullable=False, index=True)
    name = db.Column(db.String(64), nullable=False)
    tags = db.Column(db.Text, nullable=False, default="")
    add_to_cards = db.Column(db.Boolean, nullable=False, default=False)
    loras = db.Column(db.Text, nullable=False, default="")   # comma-separated Lora names
    __table_args__ = (
        db.UniqueConstraint("user_id", "name", name="uq_preset_user_name"),
    )

class Setting(db.Model):
    """A configuration value saved from the admin Configuration page. Overrides
    the environment variable of the same name."""
    __tablename__ = "app_setting"
    key = db.Column(db.String(64), primary_key=True)
    value = db.Column(db.Text, nullable=False)