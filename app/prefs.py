"""Reads/writes user-facing preferences (dark mode, pagination, pack
thumbnails, hidden tags) for both logged-in users (stored in the DB) and
anonymous visitors (stored in their session cookie)."""
from flask import session
from flask_login import current_user
DEFAULTS = {
    "dark_mode": False,
    "pack_thumbnails": False,
    "per_page": "25",
    "hidden_tags": [],
}
def get_pref(name):
    if current_user.is_authenticated:
        if name == "hidden_tags":
            return [h.name for h in current_user.hidden_tags]
        return getattr(current_user, name)
    return session.get(f"pref_{name}", DEFAULTS[name])
def set_anon_prefs(dark_mode, pack_thumbnails, per_page, hidden_tags):
    session["pref_dark_mode"] = dark_mode
    session["pref_pack_thumbnails"] = pack_thumbnails
    session["pref_per_page"] = per_page
    session["pref_hidden_tags"] = hidden_tags
def clear_anon_prefs():
    for name in DEFAULTS:
        session.pop(f"pref_{name}", None)