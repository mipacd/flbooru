(function () {
  const $ = (id) => document.getElementById(id);
  const fileInput = $("file-input");
  const preview = $("preview");
  const prevBtn = $("prev-btn");
  const nextBtn = $("next-btn");
  const indexLabel = $("carousel-index");
  const tagsContainer = $("tags-container");
  const warning = $("upload-warning");
  const form = $("upload-form");
  const urlInput = $("url-input");
  const urlBtn = $("url-preview-btn");
  const urlToken = $("url-token");
  const urlStatus = $("url-status");
  const autotagEnabled = form.dataset.autotagEnabled === "true";
  let files = [];
  let urls = [];          // object URLs for `files`
  let remote = null;      // previewed URL: { token, url, name, isVideo, src }
  let staleToken = "";    // a preview that was abandoned and can be deleted server-side
  let current = 0;
  // The carousel shows the chosen files followed by the previewed URL (if any).
  function entries() {
    const list = files.map((f, i) => ({
      key: `file-${i}`, name: f.name, isVideo: f.type.startsWith("video/"),
      src: urls[i], tagsId: `tags-${i}`,
    }));
    if (remote) {
      list.push({ key: "url", name: remote.name, isVideo: remote.isVideo,
                  src: remote.src, tagsId: "tags-url" });
    }
    return list;
  }
  function showWarning(text) {
    warning.textContent = text;
    warning.hidden = false;
  }
  function setUrlStatus(text, isError) {
    urlStatus.textContent = text || "";
    urlStatus.hidden = !text;
    urlStatus.classList.toggle("is-error", !!isError);
  }
  function clearUrls() {
    urls.forEach((u) => URL.revokeObjectURL(u));
    urls = [];
  }
  // ---------- Tag suggestions ----------
  async function requestSuggestions(fd) {
    const res = await fetch("/api/suggest-tags", { method: "POST", body: fd });
    const data = await res.json();
    if (data.error) throw new Error(data.error);
    return data.tags;
  }
  function fetchSuggestionsFor(file) {
    return () => {
      const fd = new FormData();
      fd.append("file", file);
      return requestSuggestions(fd);
    };
  }
  function fetchSuggestionsForUrl() {
    return () => {
      const fd = new FormData();
      fd.append("url_token", remote ? remote.token : "");
      return requestSuggestions(fd);
    };
  }
  // ---------- Tags inputs ----------
  // One persistent tags input (+ optional "Suggest Tags" button) per item, kept
  // in the DOM so values survive navigation; only the current one is visible.
  function makeSlide(key, name, suffix, inputName, fetcher) {
    const wrap = document.createElement("div");
    wrap.className = "autocomplete tags-slide";
    wrap.dataset.key = key;
    const label = document.createElement("label");
    label.textContent = `Tags for \u201c${name}\u201d`;
    label.htmlFor = `tags-${suffix}`;
    const input = document.createElement("input");
    input.type = "text";
    input.id = `tags-${suffix}`;
    input.name = inputName;
    input.placeholder = "e.g. vacation, beach, 2024";
    const sugg = document.createElement("div");
    sugg.className = "suggestions";
    sugg.id = `suggestions-${suffix}`;
    sugg.hidden = true;
    wrap.append(label, input, sugg);
    if (fetcher) {
      const suggestBtn = document.createElement("button");
      suggestBtn.type = "button";
      suggestBtn.className = "suggest-btn";
      suggestBtn.id = `suggest-btn-${suffix}`;
      suggestBtn.textContent = "Suggest Tags";
      const suggestBox = document.createElement("div");
      suggestBox.className = "suggested-tags";
      suggestBox.id = `suggested-${suffix}`;
      suggestBox.hidden = true;
      wrap.append(suggestBtn, suggestBox);
      setupSuggestTags(suggestBtn, input, suggestBox, fetcher);
    }
    setupAutocomplete(input, sugg, commaTokenizer);
    return wrap;
  }
  function urlSlide() {
    return tagsContainer.querySelector('.tags-slide[data-key="url"]');
  }
  function buildFileSlides() {
    tagsContainer.querySelectorAll('.tags-slide:not([data-key="url"])')
      .forEach((el) => el.remove());
    const before = urlSlide();
    files.forEach((f, i) => {
      const fetcher = autotagEnabled && f.type.startsWith("image/")
        ? fetchSuggestionsFor(f) : null;
      tagsContainer.insertBefore(
        makeSlide(`file-${i}`, f.name, String(i), `tags_${i}`, fetcher), before);
    });
  }
  function updateActiveTagsSlide() {
    const entry = entries()[current];
    tagsContainer.querySelectorAll(".tags-slide").forEach((el) => {
      el.hidden = !entry || el.dataset.key !== entry.key;
    });
  }
  // ---------- Preview carousel ----------
  function render() {
    const list = entries();
    preview.innerHTML = "";
    if (!list.length) {
      preview.innerHTML = '<p class="preview-empty">Choose files or enter a URL below to begin</p>';
      prevBtn.hidden = true;
      nextBtn.hidden = true;
      indexLabel.textContent = "";
      updateActiveTagsSlide();
      return;
    }
    if (current >= list.length) current = list.length - 1;
    const showArrows = list.length > 1;
    prevBtn.hidden = !showArrows;
    nextBtn.hidden = !showArrows;
    indexLabel.textContent = `${current + 1} / ${list.length}`;
    const entry = list[current];
    let mediaEl;
    if (entry.isVideo) {
      mediaEl = document.createElement("video");
      mediaEl.controls = true;
      mediaEl.muted = true;
    } else {
      mediaEl = document.createElement("img");
      mediaEl.alt = entry.name;
    }
    mediaEl.src = entry.src;
    preview.appendChild(mediaEl);
    const caption = document.createElement("p");
    caption.className = "preview-caption";
    caption.textContent = entry.name;
    preview.appendChild(caption);
    updateActiveTagsSlide();
  }
  function goTo(index) {
    const n = entries().length;
    if (!n) return;
    current = ((index % n) + n) % n;
    render();
  }
  // ---------- URL preview ----------
  function setRemote(data) {
    const old = urlSlide();
    // Keep typed tags if the same URL is simply previewed again.
    const keep = old && remote && remote.url === data.url
      ? old.querySelector("input").value : "";
    if (old) old.remove();
    remote = {
      token: data.token, url: data.url, name: data.name,
      isVideo: data.media_type === "video", src: data.preview_url,
    };
    urlToken.value = data.token;
    const fetcher = autotagEnabled && !remote.isVideo ? fetchSuggestionsForUrl() : null;
    const slide = makeSlide("url", data.name, "url", "tags_url", fetcher);
    slide.querySelector("input").value = keep;
    tagsContainer.appendChild(slide);
    current = entries().length - 1;   // show the new preview
    render();
  }
  function clearRemote() {
    if (!remote) return;
    staleToken = remote.token;
    const slide = urlSlide();
    if (slide) slide.remove();
    remote = null;
    urlToken.value = "";
    render();
  }
  async function previewUrl() {
    const url = urlInput.value.trim();
    if (!url) {
      setUrlStatus("Enter a URL first.", true);
      return false;
    }
    urlBtn.disabled = true;
    setUrlStatus("Downloading\u2026");
    try {
      const res = await fetch("/api/url-preview", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url, replace: staleToken || (remote ? remote.token : "") }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || data.error) throw new Error(data.error || "Could not load that URL.");
      staleToken = "";
      setRemote(data);
      setUrlStatus("");
      warning.hidden = true;
      return true;
    } catch (err) {
      setUrlStatus(err.message || "Could not load that URL.", true);
      return false;
    } finally {
      urlBtn.disabled = false;
    }
  }
  urlBtn.addEventListener("click", previewUrl);
  urlInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {       // Enter previews instead of submitting the form
      e.preventDefault();
      previewUrl();
    }
  });
  urlInput.addEventListener("input", () => {
    // The preview no longer matches what is typed.
    if (remote && urlInput.value.trim() !== remote.url) clearRemote();
    setUrlStatus("");
  });
  // ---------- Files ----------
  fileInput.addEventListener("change", () => {
    clearUrls();
    files = Array.from(fileInput.files);
    urls = files.map((f) => URL.createObjectURL(f));
    current = 0;
    warning.hidden = true;
    buildFileSlides();
    render();
  });
  prevBtn.addEventListener("click", () => goTo(current - 1));
  nextBtn.addEventListener("click", () => goTo(current + 1));
  // ---------- Submit ----------
  form.addEventListener("submit", (e) => {
    const typedUrl = urlInput.value.trim();
    if (typedUrl && !(remote && remote.url === typedUrl)) {
      // A URL was typed but not previewed: load it first so it can be tagged.
      e.preventDefault();
      previewUrl().then((ok) => {
        if (ok) showWarning("Add at least one tag for the URL, then upload again.");
      });
      return;
    }
    const list = entries();
    if (!list.length) {
      e.preventDefault();
      showWarning("Choose at least one file or enter a URL.");
      return;
    }
    const untagged = [];
    list.forEach((entry, i) => {
      const input = $(entry.tagsId);
      const tagCount = input
        ? input.value.split(",").map((s) => s.trim()).filter(Boolean).length
        : 0;
      if (tagCount === 0) untagged.push(i);
    });
    if (untagged.length) {
      e.preventDefault();
      showWarning(list.length === 1
        ? "Please add at least one tag before uploading."
        : `${untagged.length} of ${list.length} item(s) are missing tags.`);
      goTo(untagged[0]);
    }
  });
})();