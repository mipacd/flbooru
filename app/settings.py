from flask import Blueprint, render_template, request, redirect, url_for, flash
from flask_login import current_user
from .models import db, HiddenTag
from .main import parse_tags, PAGE_SIZE_CHOICES
from . import prefs
bp = Blueprint("settings", __name__)
@bp.route("/settings", methods=["GET", "POST"])
def settings_page():
    if request.method == "POST":
        dark_mode = request.form.get("dark_mode") == "on"
        pack_thumbnails = request.form.get("pack_thumbnails") == "on"
        per_page = request.form.get("per_page")
        if per_page not in PAGE_SIZE_CHOICES:
            per_page = prefs.get_pref("per_page")
        hidden_tags = sorted(set(parse_tags(request.form.get("hidden_tags", ""))))
        if current_user.is_authenticated:
            current_user.dark_mode = dark_mode
            current_user.pack_thumbnails = pack_thumbnails
            current_user.per_page = per_page
            wanted = set(hidden_tags)
            existing = {h.name for h in current_user.hidden_tags}
            for h in list(current_user.hidden_tags):
                if h.name not in wanted:
                    current_user.hidden_tags.remove(h)
            for name in wanted - existing:
                current_user.hidden_tags.append(HiddenTag(name=name))
            db.session.commit()
        else:
            prefs.set_anon_prefs(dark_mode, pack_thumbnails, per_page, hidden_tags)
        flash("Settings saved.")
        return redirect(url_for("settings.settings_page"))
    hidden = ", ".join(sorted(prefs.get_pref("hidden_tags")))
    return render_template(
        "settings.html",
        hidden_tags=hidden,
        page_size_choices=PAGE_SIZE_CHOICES,
        dark_mode=prefs.get_pref("dark_mode"),
        pack_thumbnails=prefs.get_pref("pack_thumbnails"),
        per_page=prefs.get_pref("per_page"),
    )