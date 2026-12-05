"""Admin-only pages."""
from flask import (Blueprint, abort, current_app, flash, redirect,
                   render_template, request, url_for)
from flask_login import current_user, login_required

from . import siteconfig

bp = Blueprint("admin", __name__)


@bp.route("/admin/config", methods=["GET", "POST"])
@login_required
def config_page():
    if not current_user.is_admin:
        abort(403)
    cfg = current_app.config
    defaults = cfg["ENV_DEFAULTS"]
    fields = siteconfig.FIELDS
    errors = {}
    if request.method == "POST":
        if request.form.get("action") == "reset":
            siteconfig.reset()
            flash("Configuration reset to the environment defaults.")
            return redirect(url_for("admin.config_page"))
        values = {}
        for field in fields:
            try:
                values[field.key] = field.parse(request.form.get(field.key, ""))
            except ValueError as exc:
                errors[field.key] = str(exc)
        if not errors:
            errors = siteconfig.cross_validate(values)
        if not errors:
            siteconfig.save(values, defaults)
            flash("Configuration saved.")
            return redirect(url_for("admin.config_page"))
        flash("Some settings are invalid, so nothing was saved.", "warning")
        # Re-show what was typed
        shown = {f.key: (request.form.get(f.key) == "on") if f.kind == "bool"
                 else request.form.get(f.key, "") for f in fields}
    else:
        shown = {f.key: cfg[f.key] if f.kind == "bool" else f.dump(cfg[f.key])
                 for f in fields}
    # Settings that currently override their environment value
    modified = {f.key: f.dump(defaults[f.key]) for f in fields
                if cfg[f.key] != defaults[f.key]}
    return render_template(
        "admin_config.html",
        sections=siteconfig.SECTIONS,
        shown=shown,
        errors=errors,
        modified=modified,
        notices=siteconfig.notices(cfg),
    )