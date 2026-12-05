"""Settings that admins can change at runtime from the Configuration page.

Environment variables provide the defaults. Values saved from the page live
in the `app_setting` table and override them. Overrides are re-applied to
app.config at the start of every request, so every Gunicorn worker picks up a
change right away, without a restart."""
import math
import os
from collections import namedtuple
from urllib.parse import urlsplit

from .models import Setting, db

Section = namedtuple("Section", "id title hint fields")


class Field:
    """One configurable value. `kind` is bool, int, float, str, text or url."""

    def __init__(self, key, label, kind, hint="", min=None, max=None, step=None,
                 choices=None, required=True, max_length=255):
        self.key = key
        self.label = label
        self.kind = kind
        self.hint = hint
        self.min = min
        self.max = max
        self.step = step
        self.choices = choices          # [(value, label), ...]
        self.required = required
        self.max_length = max_length

    def parse(self, raw):
        """Text (from the form or the database) -> typed value.
        Raises ValueError with a message that can be shown to the admin."""
        if self.kind == "bool":
            return str(raw or "").strip().lower() in ("1", "true", "yes", "on")
        text = str(raw or "").strip()
        allowed = [c for c, _ in self.choices] if self.choices else None
        if self.kind in ("int", "float"):
            try:
                value = int(text) if self.kind == "int" else float(text)
            except ValueError:
                raise ValueError("Enter a whole number." if self.kind == "int"
                                 else "Enter a number.")
            if self.kind == "float" and not math.isfinite(value):
                raise ValueError("Enter a number.")
            if allowed is not None and value not in allowed:
                raise ValueError("Choose one of the listed options.")
            if ((self.min is not None and value < self.min)
                    or (self.max is not None and value > self.max)):
                raise ValueError(f"Must be between {self.min} and {self.max}.")
            if self.kind == "int" and self.step and (value - (self.min or 0)) % self.step:
                raise ValueError(f"Must be a multiple of {self.step}.")
            return value
        if len(text) > self.max_length:
            raise ValueError(f"Must be {self.max_length} characters or fewer.")
        if not text and self.required:
            raise ValueError("This cannot be empty.")
        if allowed is not None and text not in allowed:
            raise ValueError("Choose one of the listed options.")
        if self.kind == "url":
            try:
                parts = urlsplit(text)
            except ValueError:
                parts = None
            if parts is None or parts.scheme not in ("http", "https") or not parts.netloc:
                raise ValueError("Enter a URL starting with http:// or https://.")
            text = text.rstrip("/")
        return text

    def dump(self, value):
        """Typed value -> text for the database and for form inputs."""
        if self.kind == "bool":
            return "true" if value else "false"
        if self.kind == "float":
            return repr(float(value))
        return str(value)


SECTIONS = [
    Section("duplicates", "Duplicate detection",
            "Rejects uploaded or generated images that look the same as an existing one.", [
        Field("DUPLICATE_DETECTION_ENABLED", "Detect duplicates", "bool"),
        Field("DUPLICATE_THRESHOLD", "Similarity threshold", "int", min=0, max=64,
              hint="Maximum differing bits out of 64. 0 only rejects exact fingerprint "
                   "matches; higher values also catch near-duplicates."),
    ]),
    Section("upscale", "Upscale model",
            "AI-upscaled downloads on the item page.", [
        Field("UPSCALE_ENABLED", "Offer upscaled downloads", "bool"),
        Field("UPSCALE_MODEL", "Model", "str",
              choices=[("fsrcnn", "FSRCNN"), ("espcn", "ESPCN"),
                       ("edsr", "EDSR"), ("lapsrn", "LapSRN")]),
        Field("UPSCALE_MODEL_SCALE", "Model scale", "int",
              choices=[(2, "2\u00d7"), (3, "3\u00d7"), (4, "4\u00d7"), (8, "8\u00d7")],
              hint="Must match a model file in the model directory, for example FSRCNN_x4.pb."),
    ]),
    Section("autotag", "Auto-tagging",
            "The \u201cSuggest Tags\u201d button on the upload and item pages.", [
        Field("AUTOTAG_ENABLED", "Enable tag suggestions", "bool"),
        Field("AUTOTAG_MAX_SUGGESTIONS", "Maximum suggestions", "int", min=1, max=100),
        Field("AUTOTAG_MIN_SCORE", "Minimum score", "float", min=0, max=1,
              hint="Between 0 and 1. Raise it to show fewer, more confident tags."),
    ]),
    Section("sd", "Stable Diffusion",
            "Image generation through an AUTOMATIC1111-compatible API.", [
        Field("SD_ENABLED", "Enable image generation", "bool"),
        Field("SD_API_URL", "API URL", "url",
              hint="Base URL of the server; /sdapi/v1/txt2img is appended."),
        Field("SD_NEGATIVE_PROMPT", "Negative prompt", "text", required=False, max_length=2000),
        Field("SD_STEPS", "Steps", "int", min=1, max=150),
        Field("SD_CFG_SCALE", "CFG scale", "float", min=1, max=30),
        Field("SD_SAMPLER_NAME", "Sampler", "str", max_length=64),
        Field("SD_SCHEDULER", "Scheduler", "str", max_length=64),
        Field("SD_TIMEOUT", "Timeout (seconds)", "int", min=5, max=3600,
              hint="How long to wait for one image. Keep it below Gunicorn's --timeout."),
        Field("SD_DEFAULT_WIDTH", "Default width", "int", min=64, max=8192, step=8),
        Field("SD_DEFAULT_HEIGHT", "Default height", "int", min=64, max=8192, step=8),
        Field("SD_MAX_DIMENSION", "Maximum dimension", "int", min=64, max=8192, step=8,
              hint="Largest width or height a user can request."),
        Field("SD_LORA_TAG_SUGGESTIONS", "Lora tag suggestions", "int", min=0, max=200,
              hint="Number of most frequent training tags offered per Lora."),
        Field("SD_LORA_WEIGHT", "Lora weight", "float", min=-2, max=2,
              hint="Weight used in <lora:name:WEIGHT>."),
    ]),
]
FIELDS = [f for section in SECTIONS for f in section.fields]
KEYS = [f.key for f in FIELDS]


def apply_overrides(config):
    """Sets every configurable key in `config` to its saved override, or back
    to the environment default when there is none."""
    defaults = config["ENV_DEFAULTS"]
    stored = {s.key: s.value for s in Setting.query.all()}
    for field in FIELDS:
        value = defaults[field.key]
        if field.key in stored:
            try:
                value = field.parse(stored[field.key])
            except ValueError:
                pass   # unusable saved value: fall back to the environment
        config[field.key] = value


def cross_validate(values):
    """Checks that span several fields. Returns {key: error}."""
    errors = {}
    for key in ("SD_DEFAULT_WIDTH", "SD_DEFAULT_HEIGHT"):
        if values[key] > values["SD_MAX_DIMENSION"]:
            errors[key] = "Cannot be larger than the maximum dimension."
    return errors


def save(values, defaults):
    """Stores only the values that differ from the environment defaults, so
    untouched settings keep following the environment."""
    existing = {s.key: s for s in Setting.query.filter(Setting.key.in_(KEYS)).all()}
    for field in FIELDS:
        value = values[field.key]
        row = existing.get(field.key)
        if value == defaults[field.key]:
            if row is not None:
                db.session.delete(row)
        elif row is not None:
            row.value = field.dump(value)
        else:
            db.session.add(Setting(key=field.key, value=field.dump(value)))
    db.session.commit()


def reset():
    Setting.query.filter(Setting.key.in_(KEYS)).delete(synchronize_session=False)
    db.session.commit()


def notices(config):
    """Per-section warnings about things the page can't fix (missing model files)."""
    out = {}
    if config["UPSCALE_ENABLED"]:
        name = f"{config['UPSCALE_MODEL'].upper()}_x{config['UPSCALE_MODEL_SCALE']}.pb"
        if not os.path.exists(os.path.join(config["UPSCALE_MODEL_DIR"], name)):
            out["upscale"] = (f"{name} was not found in the model directory. "
                              "Upscaling will fail until it is added.")
    if config["AUTOTAG_ENABLED"]:
        needed = ("clip_vision.onnx", "clip_text.onnx", "clip_tokenizer.json",
                  "tag_vocabulary.txt")
        missing = [n for n in needed
                   if not os.path.exists(os.path.join(config["AUTOTAG_MODEL_DIR"], n))]
        if missing:
            out["autotag"] = "Missing from the model directory: " + ", ".join(missing) + "."
    return out