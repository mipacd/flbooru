import os
from flask import Flask, request
from flask_login import LoginManager
from .models import db, User
from sqlalchemy import text
from . import prefs, siteconfig


SCHEMA_LOCK_ID = 727001


login_manager = LoginManager()
login_manager.login_view = "auth.login"


def _flag(name, default):
    return os.environ.get(name, default).lower() in ("1", "true", "yes", "on")


@login_manager.user_loader
def load_user(user_id):
    return db.session.get(User, int(user_id))


def ensure_admin():
    """Create or update the admin account from environment variables on startup."""
    username = os.environ.get("ADMIN_USERNAME")
    password = os.environ.get("ADMIN_PASSWORD")
    if not username or not password:
        return
    admin = User.query.filter_by(username=username).first()
    if admin is None:
        admin = User(username=username)
        db.session.add(admin)
    admin.is_admin = True
    admin.set_password(password)  # env var is the source of truth on each start
    db.session.commit()


def upgrade_schema():
    """Additive changes to tables that older deployments already have
    (create_all() creates missing tables, never missing columns)."""
    db.session.execute(text(
        "ALTER TABLE tag ADD COLUMN IF NOT EXISTS category_id INTEGER "
        "REFERENCES tag_category(id) ON DELETE SET NULL"))
    db.session.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_tag_category_id ON tag (category_id)"))
    db.session.execute(text(
        "ALTER TABLE media ADD COLUMN IF NOT EXISTS source_url TEXT"))


def create_app():
    app = Flask(__name__)
    data_dir = os.environ.get("DATA_DIR", "/data")
    app.config.update(
        SECRET_KEY=os.environ.get("SECRET_KEY", "dev-secret"),
        SQLALCHEMY_DATABASE_URI=os.environ["DATABASE_URL"],
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        UPLOAD_FOLDER=os.path.join(data_dir, "uploads"),
        THUMB_FOLDER=os.path.join(data_dir, "thumbs"),
        CACHE_FOLDER=os.path.join(data_dir, "cache"),
        # ---- Upload by URL ----
        URL_UPLOAD_MAX_MB=int(os.environ.get("URL_UPLOAD_MAX_MB", "500")),
        URL_UPLOAD_ALLOW_PRIVATE=_flag("URL_UPLOAD_ALLOW_PRIVATE", "false"),
        # ---- Everything below (except the *_MODEL_DIR paths) is only a default:
        # admins can override it at runtime on the Configuration page. ----
        UPSCALE_ENABLED=_flag("UPSCALE_ENABLED", "false"),
        UPSCALE_MODEL=os.environ.get("UPSCALE_MODEL", "fsrcnn").lower(),
        UPSCALE_MODEL_SCALE=int(os.environ.get("UPSCALE_MODEL_SCALE", "4")),
        UPSCALE_MODEL_DIR=os.environ.get("UPSCALE_MODEL_DIR", "/models"),
        AUTOTAG_ENABLED=_flag("AUTOTAG_ENABLED", "false"),
        AUTOTAG_MODEL_DIR=os.environ.get("AUTOTAG_MODEL_DIR", "/models/clip"),
        AUTOTAG_MAX_SUGGESTIONS=int(os.environ.get("AUTOTAG_MAX_SUGGESTIONS", "12")),
        AUTOTAG_MIN_SCORE=float(os.environ.get("AUTOTAG_MIN_SCORE", "0.01")),
        DUPLICATE_DETECTION_ENABLED=_flag("DUPLICATE_DETECTION_ENABLED", "true"),
        DUPLICATE_THRESHOLD=int(os.environ.get("DUPLICATE_THRESHOLD", "5")),
        # ---- Stable Diffusion txt2img ----
        SD_ENABLED=_flag("SD_ENABLED", "false"),
        SD_API_URL=os.environ.get("SD_API_URL", "http://host.docker.internal:7860").rstrip("/"),
        SD_NEGATIVE_PROMPT=os.environ.get(
            "SD_NEGATIVE_PROMPT",
            "lowres, blurry, jpeg artifacts, watermark, text, deformed",
        ),
        SD_STEPS=int(os.environ.get("SD_STEPS", "25")),
        SD_CFG_SCALE=float(os.environ.get("SD_CFG_SCALE", "7.0")),
        SD_SAMPLER_NAME=os.environ.get("SD_SAMPLER_NAME", "DPM++ 2M"),
        SD_SCHEDULER=os.environ.get("SD_SCHEDULER", "Karras"),
        SD_TIMEOUT=int(os.environ.get("SD_TIMEOUT", "300")),
        SD_DEFAULT_WIDTH=int(os.environ.get("SD_DEFAULT_WIDTH", "512")),
        SD_DEFAULT_HEIGHT=int(os.environ.get("SD_DEFAULT_HEIGHT", "512")),
        SD_MAX_DIMENSION=int(os.environ.get("SD_MAX_DIMENSION", "2048")),
        SD_LORA_TAG_SUGGESTIONS=int(os.environ.get("SD_LORA_TAG_SUGGESTIONS", "20")),
        SD_LORA_WEIGHT=float(os.environ.get("SD_LORA_WEIGHT", "1")),
        MAX_CONTENT_LENGTH=4 * 1024 ** 3,  # 4 GB
    )
    # Snapshot of the environment-derived values, used as the defaults for the
    # admin Configuration page.
    app.config["ENV_DEFAULTS"] = {key: app.config[key] for key in siteconfig.KEYS}
    db.init_app(app)
    login_manager.init_app(app)
    from .auth import bp as auth_bp
    from .main import bp as main_bp
    from .settings import bp as settings_bp
    from .generate import bp as generate_bp
    from .tags import bp as tags_bp
    from .admin import bp as admin_bp
    app.register_blueprint(auth_bp)
    app.register_blueprint(main_bp)
    app.register_blueprint(settings_bp)
    app.register_blueprint(generate_bp)
    app.register_blueprint(tags_bp)
    app.register_blueprint(admin_bp)

    @app.context_processor
    def inject_prefs():
        return {"dark_mode_pref": prefs.get_pref("dark_mode")}

    @app.before_request
    def apply_runtime_settings():
        # Saved admin settings win over the environment. Loading them per
        # request keeps every worker in sync without a restart.
        if request.endpoint != "static":
            siteconfig.apply_overrides(app.config)

    with app.app_context():
        # Serialize schema setup across Gunicorn workers. The lock is held by
        # this transaction and released when it commits.
        db.session.execute(text("SELECT pg_advisory_xact_lock(:id)"),
                           {"id": SCHEMA_LOCK_ID})
        db.create_all()
        upgrade_schema()
        ensure_admin()
        db.session.commit()  # releases the lock
        for key in ("UPLOAD_FOLDER", "THUMB_FOLDER", "CACHE_FOLDER"):
            os.makedirs(app.config[key], exist_ok=True)

    @app.cli.command("backfill-hashes")
    def backfill_hashes():
        """Compute duplicate-detection fingerprints for existing images."""
        from .models import Media
        from .media import compute_dhash, to_signed
        upload_dir = app.config["UPLOAD_FOLDER"]
        pending = Media.query.filter(Media.media_type == "image", Media.phash.is_(None)).all()
        done = 0
        for m in pending:
            try:
                with open(os.path.join(upload_dir, m.stored_name), "rb") as fh:
                    m.phash = to_signed(compute_dhash(fh))
                done += 1
            except Exception as exc:  # unreadable file; skip it
                print(f"Skipping media {m.id}: {exc}")
        db.session.commit()
        print(f"Computed fingerprints for {done} of {len(pending)} image(s).")
    return app