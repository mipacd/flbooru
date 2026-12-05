"""Auto-tagging with CLIP (zero-shot classification over a tag vocabulary).
Images and candidate tags are embedded into the same space. For each image,
its embedding is compared with every candidate tag's embedding, the
similarities are converted to probabilities with a softmax, and the most
likely tags are returned. Candidate text embeddings are computed once and
cached on disk.
Runtime dependencies (no PyTorch needed): onnxruntime, tokenizers, numpy, Pillow.
"""
import hashlib
import os
import numpy as np
import onnxruntime as ort
from flask import current_app
from PIL import Image, ImageOps
from tokenizers import Tokenizer
IMAGE_SIZE = 224
CONTEXT_LENGTH = 77
PAD_TOKEN = "<|endoftext|>"
PROMPT = "a photo of {}."
LOGIT_SCALE = 100.0  # CLIP's learned temperature (1 / 0.01)
MEAN = np.array([0.48145466, 0.4578275, 0.40821073], dtype=np.float32)
STD = np.array([0.26862954, 0.26130258, 0.27577711], dtype=np.float32)
_state = None  # lazily loaded per worker process
_vocab_cache = None

def _normalize(x):
    return x / np.linalg.norm(x, axis=-1, keepdims=True)

def _read_vocabulary(path):
    """Returns (unique normalized labels, raw file bytes for cache keying)."""
    with open(path, "rb") as fh:
        raw = fh.read()
    labels, seen = [], set()
    for line in raw.decode("utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name = line.lower().replace(" ", "_")
        if name not in seen:
            seen.add(name)
            labels.append(name)
    return labels, raw

def vocabulary_tags():
    """All tag names from tag_vocabulary.txt, even if auto-tagging models
    aren't loaded. Used to seed the tag autocomplete with the full vocabulary,
    not just tags already used on uploads."""
    global _vocab_cache
    if _vocab_cache is not None:
        return _vocab_cache
    vocab_path = os.path.join(current_app.config["AUTOTAG_MODEL_DIR"], "tag_vocabulary.txt")
    if not os.path.exists(vocab_path):
        _vocab_cache = []
        return _vocab_cache
    labels, _ = _read_vocabulary(vocab_path)
    _vocab_cache = labels
    return _vocab_cache

def _encode_labels(text_session, tokenizer, labels, cache_key):
    """Text embeddings for every label, cached on disk."""
    cache_path = os.path.join(current_app.config["CACHE_FOLDER"], f"clip_labels_{cache_key}.npy")
    if os.path.exists(cache_path):
        return np.load(cache_path)
    input_names = {inp.name for inp in text_session.get_inputs()}
    prompts = [PROMPT.format(label.replace("_", " ")) for label in labels]
    chunks = []
    for start in range(0, len(prompts), 256):
        encodings = tokenizer.encode_batch(prompts[start:start + 256])
        feed = {}
        if "input_ids" in input_names:
            feed["input_ids"] = np.array([e.ids for e in encodings], dtype=np.int64)
        if "attention_mask" in input_names:
            feed["attention_mask"] = np.array([e.attention_mask for e in encodings], dtype=np.int64)
        chunks.append(text_session.run(None, feed)[0])
    embeds = _normalize(np.concatenate(chunks).astype(np.float32))
    tmp_path = f"{cache_path}.{os.getpid()}.tmp.npy"
    np.save(tmp_path, embeds)
    os.replace(tmp_path, cache_path)
    return embeds

def _load():
    global _state
    if _state is not None:
        return _state
    model_dir = current_app.config["AUTOTAG_MODEL_DIR"]
    paths = {
        "vision": os.path.join(model_dir, "clip_vision.onnx"),
        "text": os.path.join(model_dir, "clip_text.onnx"),
        "tokenizer": os.path.join(model_dir, "clip_tokenizer.json"),
        "vocab": os.path.join(model_dir, "tag_vocabulary.txt"),
    }
    missing = [p for p in paths.values() if not os.path.exists(p)]
    if missing:
        raise RuntimeError("Auto-tagging files missing: " + ", ".join(missing))
    labels, vocab_raw = _read_vocabulary(paths["vocab"])
    if not labels:
        raise RuntimeError("Tag vocabulary is empty")
    tokenizer = Tokenizer.from_file(paths["tokenizer"])
    tokenizer.enable_truncation(max_length=CONTEXT_LENGTH)
    tokenizer.enable_padding(
        length=CONTEXT_LENGTH,
        pad_id=tokenizer.token_to_id(PAD_TOKEN),
        pad_token=PAD_TOKEN,
    )
    providers = ["CPUExecutionProvider"]
    text_session = ort.InferenceSession(paths["text"], providers=providers)
    vision_session = ort.InferenceSession(paths["vision"], providers=providers)
    # The cache key covers the vocabulary, the prompt, and the text model file,
    # so changing any of them automatically rebuilds the embeddings.
    cache_key = hashlib.sha256(
        vocab_raw + PROMPT.encode() + str(os.path.getsize(paths["text"])).encode()
    ).hexdigest()[:16]
    label_embeds = _encode_labels(text_session, tokenizer, labels, cache_key)
    _state = {
        "labels": labels,
        "label_embeds": label_embeds,
        "vision": vision_session,
    }
    return _state
def _preprocess(path):
    """CLIP preprocessing: resize shortest side, center crop, normalize."""
    with Image.open(path) as im:
        im = ImageOps.exif_transpose(im).convert("RGB")
        w, h = im.size
        scale = IMAGE_SIZE / min(w, h)
        im = im.resize((max(IMAGE_SIZE, round(w * scale)),
                        max(IMAGE_SIZE, round(h * scale))), Image.BICUBIC)
        w, h = im.size
        left = (w - IMAGE_SIZE) // 2
        top = (h - IMAGE_SIZE) // 2
        im = im.crop((left, top, left + IMAGE_SIZE, top + IMAGE_SIZE))
        arr = np.asarray(im, dtype=np.float32) / 255.0
    arr = (arr - MEAN) / STD
    return arr.transpose(2, 0, 1)[None].astype(np.float32)
def suggest_tags(image_path, top_k=None, min_score=None):
    """Returns up to `top_k` tag names (most likely first) for an image."""
    cfg = current_app.config
    top_k = top_k or cfg["AUTOTAG_MAX_SUGGESTIONS"]
    min_score = cfg["AUTOTAG_MIN_SCORE"] if min_score is None else min_score
    st = _load()
    pixels = _preprocess(image_path)
    out = st["vision"].run(None, {"pixel_values": pixels})[0]
    image_embed = _normalize(out[0].astype(np.float32))
    logits = LOGIT_SCALE * (st["label_embeds"] @ image_embed)
    logits -= logits.max()
    probs = np.exp(logits)
    probs /= probs.sum()
    order = np.argsort(-probs)[:top_k]
    return [st["labels"][i] for i in order if probs[i] >= min_score]