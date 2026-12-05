from flask import Blueprint, render_template, request, redirect, url_for, flash
from flask_login import login_user, logout_user
from .models import db, User, HiddenTag
from .main import PAGE_SIZE_CHOICES
from . import prefs
bp = Blueprint("auth", __name__)
@bp.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        confirm = request.form.get("confirm_password", "")
        if not username or len(password) < 8:
            flash("Username is required and password must be at least 8 characters.")
        elif password != confirm:
            flash("Passwords do not match.")
        elif User.query.filter_by(username=username).first():
            flash("That username is taken.")
        else:
            user = User(username=username)
            user.set_password(password)
            # Carry over whatever this browser had configured anonymously.
            user.dark_mode = prefs.get_pref("dark_mode")
            user.pack_thumbnails = prefs.get_pref("pack_thumbnails")
            per_page = prefs.get_pref("per_page")
            if per_page in PAGE_SIZE_CHOICES:
                user.per_page = per_page
            db.session.add(user)
            db.session.flush()  # assigns user.id for the HiddenTag rows below
            for name in prefs.get_pref("hidden_tags"):
                user.hidden_tags.append(HiddenTag(name=name))
            db.session.commit()
            prefs.clear_anon_prefs()
            login_user(user)
            return redirect(url_for("main.index"))
    return render_template("auth.html", mode="register")
@bp.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        user = User.query.filter_by(username=request.form.get("username", "").strip()).first()
        if user and user.check_password(request.form.get("password", "")):
            login_user(user)
            return redirect(request.args.get("next") or url_for("main.index"))
        flash("Invalid username or password.")
    return render_template("auth.html", mode="login")
@bp.route("/logout")
def logout():
    logout_user()
    return redirect(url_for("main.index"))