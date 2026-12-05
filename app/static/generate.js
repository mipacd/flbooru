(function () {
  const form = document.getElementById("generate-form");
  if (!form) return;
  const $ = (id) => document.getElementById(id);
  const layout = $("gen-layout");
  const sidebar = $("gen-sidebar");
  const sidebarToggle = $("sidebar-toggle");
  const promptsEl = $("prompts");
  const addPromptBtn = $("add-prompt-btn");
  const genBtn = $("generate-btn");
  const cancelBtn = $("cancel-btn");
  const saveBtn = $("save-btn");
  const statusEl = $("gen-status");
  const errorBox = $("gen-error");
  const cardsEl = $("gen-cards");
  const emptyEl = $("gen-empty");
  const lightbox = $("lightbox");
  const lightboxImg = lightbox.querySelector("img");
  const MAX_BATCH = Number(form.dataset.maxBatch) || 10;
  const MAX_DIM = Number(form.dataset.maxDimension) || 2048;
  const DEFAULT_W = Number(form.dataset.defaultWidth) || 512;
  const DEFAULT_H = Number(form.dataset.defaultHeight) || 512;
  const PROMPT_MAX_HEIGHT = 240;   // px; the prompt box scrolls beyond this
  const CLOSE_SVG =
    '<svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true">' +
    '<path d="M6 6 L18 18 M18 6 L6 18" stroke="currentColor" ' +
    'stroke-width="2.5" stroke-linecap="round"/></svg>';
  // Resolution presets as [width, height]. Every value is a multiple of 8.
  // Entries larger than SD_MAX_DIMENSION are left out of the dropdown.
  const SIZE_GROUPS = [
    {
      label: "Standard",
      sizes: [
        [512, 512], [768, 768], [1024, 1024],                                  // square
        [512, 768], [768, 960], [768, 1024], [576, 1024], [1024, 1536],        // portrait
        [768, 512], [960, 768], [1024, 768], [1024, 576], [1536, 1024],        // landscape
      ],
    },
    {
      label: "HD (2048)",
      sizes: [
        [2048, 2048],                                                          // square
        [1536, 2048], [1280, 2048], [1152, 2048], [1024, 2048],                // portrait
        [2048, 1536], [2048, 1280], [2048, 1152], [2048, 1024],                // landscape
      ],
    },
  ];
  let blocks = [];         // prompt blocks, in order
  let blockSeq = 0;
  let cards = [];          // { id, el, input }
  let running = false;
  let cancelled = false;
  let saving = false;
  let controller = null;
  // ---------- Sidebar (always open on page load) ----------
  function setSidebarOpen(open) {
    sidebar.hidden = !open;
    layout.classList.toggle("sidebar-collapsed", !open);
    sidebarToggle.setAttribute("aria-expanded", String(open));
    const label = open ? "Hide inputs" : "Show inputs";
    sidebarToggle.title = label;
    sidebarToggle.setAttribute("aria-label", label);
    if (open) blocks.forEach(syncPrompt);   // re-measure prompt boxes now that they're visible
  }
  sidebarToggle.addEventListener("click", () => setSidebarOpen(sidebar.hidden));
  // ---------- UI helpers ----------
  function showError(message) {
    errorBox.textContent = message || "";
    errorBox.hidden = !message;
    // Errors are shown in the sidebar, so make sure it is visible.
    if (message && sidebar.hidden) setSidebarOpen(true);
  }
  function setStatus(text, href, label) {
    statusEl.innerHTML = "";
    if (!text) {
      statusEl.hidden = true;
      return;
    }
    statusEl.hidden = false;
    statusEl.append(document.createTextNode(text));
    if (href) {
      const a = document.createElement("a");
      a.href = href;
      a.textContent = ` ${label || "View"} \u2192`;
      statusEl.append(a);
    }
  }
  function updateButtons() {
    genBtn.disabled = running;
    addPromptBtn.disabled = running;
    cancelBtn.hidden = !running;
    cancelBtn.disabled = cancelled;
    saveBtn.hidden = running || cards.length === 0;
    saveBtn.disabled = saving;
    emptyEl.hidden = cards.length > 0;
    blocks.forEach((b) => {
      b.removeBtn.hidden = blocks.length === 1;
      b.el.querySelectorAll("input, button, select, textarea").forEach((el) => {
        // Globally applied presets stay locked; everything else follows `running`.
        el.disabled = el.dataset.global === "1" ? true : running;
      });
    });
  }
  function numberField(text, value, min, max, step) {
    const label = document.createElement("label");
    label.textContent = text + " ";
    const input = document.createElement("input");
    input.type = "number";
    input.value = value;
    input.min = min;
    input.max = max;
    input.step = step;
    label.appendChild(input);
    return { label, input };
  }
  // ---------- Resolution dropdown ----------
  function gcd(a, b) {
    return b ? gcd(b, a % b) : a;
  }
  // e.g. "512 × 768 — 2:3 Portrait"
  function sizeLabel(w, h) {
    const g = gcd(w, h);
    const shape = w === h ? "Square" : (w > h ? "Landscape" : "Portrait");
    return `${w} \u00d7 ${h} \u2014 ${w / g}:${h / g} ${shape}`;
  }
  function buildSizeSelect() {
    const select = document.createElement("select");
    SIZE_GROUPS.forEach((group) => {
      const sizes = group.sizes.filter(([w, h]) => w <= MAX_DIM && h <= MAX_DIM);
      if (!sizes.length) return;
      const og = document.createElement("optgroup");
      og.label = group.label;
      sizes.forEach(([w, h]) => {
        const opt = document.createElement("option");
        opt.value = `${w}x${h}`;
        opt.textContent = sizeLabel(w, h);
        og.appendChild(opt);
      });
      select.appendChild(og);
    });
    const custom = document.createElement("option");
    custom.value = "custom";
    custom.textContent = "Custom\u2026";
    select.appendChild(custom);
    return select;
  }
  // ---------- Prompt text box ----------
  // Keeps the clear button and the box height in sync with the text.
  function syncPrompt(block) {
    const ta = block.tags;
    // A prompt is one comma-separated line; fold pasted line breaks into spaces.
    if (/[\r\n]/.test(ta.value)) ta.value = ta.value.replace(/\s*[\r\n]+\s*/g, " ");
    block.clearBtn.hidden = ta.value === "";
    if (!ta.offsetParent) return;   // not rendered (sidebar collapsed); re-synced when shown
    ta.style.height = "auto";
    const wanted = ta.scrollHeight + (ta.offsetHeight - ta.clientHeight);
    ta.style.height = `${Math.min(wanted, PROMPT_MAX_HEIGHT)}px`;
    ta.style.overflowY = wanted > PROMPT_MAX_HEIGHT ? "auto" : "hidden";
  }
  window.addEventListener("resize", () => blocks.forEach(syncPrompt));
  // ---------- Prompt blocks ----------
  function renumber() {
    blocks.forEach((b, i) => {
      b.title.textContent = `Prompt ${i + 1}`;
    });
  }
  // Presets applied to one prompt = global presets + this prompt's own picks.
  function effectivePresetIds(block) {
    const global = window.getGlobalPresetIds ? window.getGlobalPresetIds() : [];
    return [...new Set([...global, ...block.presetSel])];
  }
  function renderBlockPresets(block) {
    const list = window.getPresetInfo ? window.getPresetInfo() : [];
    const known = new Set(list.map((p) => p.id));
    for (const id of [...block.presetSel]) {
      if (!known.has(id)) block.presetSel.delete(id);
    }
    block.presetsEl.innerHTML = "";
    if (!list.length) {
      const none = document.createElement("span");
      none.className = "hint";
      none.textContent = "No presets yet.";
      block.presetsEl.appendChild(none);
      return;
    }
    const caption = document.createElement("span");
    caption.className = "hint";
    caption.textContent = "Presets:";
    block.presetsEl.appendChild(caption);
    list.forEach((p) => {
      const isGlobal = window.isGlobalPreset(p.id);
      const label = document.createElement("label");
      label.className = "preset-chip" + (isGlobal ? " is-global" : "");
      label.title = p.tags.join(", ");
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.checked = isGlobal || block.presetSel.has(p.id);
      if (isGlobal) cb.dataset.global = "1";
      cb.addEventListener("change", () => {
        if (cb.checked) block.presetSel.add(p.id);
        else block.presetSel.delete(p.id);
      });
      label.append(cb, document.createTextNode(p.name + (isGlobal ? " (global)" : "")));
      block.presetsEl.appendChild(label);
    });
  }
  function addBlock(tagsValue) {
    blockSeq += 1;
    const id = blockSeq;
    const el = document.createElement("div");
    el.className = "prompt-block";
    const header = document.createElement("div");
    header.className = "prompt-header";
    const title = document.createElement("h4");
    const removeBtn = document.createElement("button");
    removeBtn.type = "button";
    removeBtn.className = "preset-item-btn danger";
    removeBtn.textContent = "Remove";
    header.append(title, removeBtn);
    // Prompt text: auto-growing textarea + clear button + autocomplete
    const tagLabel = document.createElement("label");
    tagLabel.htmlFor = `prompt-tags-${id}`;
    tagLabel.textContent = "Tags (prompt)";
    const wrap = document.createElement("div");
    wrap.className = "autocomplete prompt-input";
    const tags = document.createElement("textarea");
    tags.id = `prompt-tags-${id}`;
    tags.rows = 1;
    tags.placeholder = "e.g. cat, sunset, oil_painting";
    tags.value = tagsValue || "";
    const clearBtn = document.createElement("button");
    clearBtn.type = "button";
    clearBtn.className = "prompt-clear";
    clearBtn.title = "Clear prompt";
    clearBtn.setAttribute("aria-label", "Clear prompt");
    clearBtn.innerHTML = CLOSE_SVG;
    const suggest = document.createElement("div");
    suggest.className = "suggestions";
    suggest.hidden = true;
    wrap.append(tags, clearBtn, suggest);
    // Size dropdown + image count on one row
    const sizeRow = document.createElement("div");
    sizeRow.className = "gen-size-row";
    const sizeField = document.createElement("label");
    sizeField.textContent = "Size ";
    const size = buildSizeSelect();
    sizeField.appendChild(size);
    const count = numberField("Images", 1, 1, MAX_BATCH, 1);
    count.label.classList.add("gen-count");
    sizeRow.append(sizeField, count.label);
    // Custom width/height: only visible when "Custom…" is selected. The inputs
    // always hold the effective size, so generate() just reads them.
    const dims = document.createElement("div");
    dims.className = "gen-dims";
    const width = numberField("Width", DEFAULT_W, 64, MAX_DIM, 8);
    const height = numberField("Height", DEFAULT_H, 64, MAX_DIM, 8);
    dims.append(width.label, height.label);
    const defaultKey = `${DEFAULT_W}x${DEFAULT_H}`;
    size.value = [...size.options].some((o) => o.value === defaultKey) ? defaultKey : "custom";
    dims.hidden = size.value !== "custom";
    size.addEventListener("change", () => {
      const custom = size.value === "custom";
      if (!custom) {
        const [w, h] = size.value.split("x");
        width.input.value = w;
        height.input.value = h;
      }
      dims.hidden = !custom;   // custom starts from the previously selected size
      if (custom) width.input.focus();
    });
    const presetsEl = document.createElement("div");
    presetsEl.className = "prompt-presets";
    const lorasEl = document.createElement("div");
    lorasEl.className = "prompt-loras";
    el.append(header, tagLabel, wrap, sizeRow, dims, presetsEl, lorasEl);
    promptsEl.appendChild(el);
    const block = {
      el, title, removeBtn, tags, clearBtn, size,
      width: width.input, height: height.input, count: count.input,
      presetsEl, presetSel: new Set(), loraSel: new Set(),
    };
    setupAutocomplete(tags, suggest, commaTokenizer);
    // Registered after the autocomplete's handler: Enter starts generating
    // (like a single-line input) unless it just picked a suggestion.
    tags.addEventListener("keydown", (e) => {
      if (e.key !== "Enter" || e.isComposing || e.defaultPrevented) return;
      e.preventDefault();
      form.requestSubmit();
    });
    // "change" is also dispatched by app.js when tags are inserted from code
    // (autocomplete picks, Lora tag suggestions).
    ["input", "change"].forEach((type) => {
      tags.addEventListener(type, () => syncPrompt(block));
    });
    clearBtn.addEventListener("click", () => {
      tags.value = "";
      syncPrompt(block);
      tags.focus();
    });
    block.loraPicker = mountLoraPicker(lorasEl, block.loraSel, () => tags);
    removeBtn.addEventListener("click", () => removeBlock(block));
    blocks.push(block);
    renumber();
    renderBlockPresets(block);
    syncPrompt(block);
    updateButtons();
  }
  function removeBlock(block) {
    if (running || blocks.length <= 1) return;
    blocks = blocks.filter((b) => b !== block);
    block.el.remove();
    renumber();
    updateButtons();
  }
  // ---------- Lightbox ----------
  function openLightbox(url) {
    lightboxImg.src = url;
    lightbox.hidden = false;
  }
  function closeLightbox() {
    lightbox.hidden = true;
    lightboxImg.removeAttribute("src");
  }
  lightbox.addEventListener("click", closeLightbox);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !lightbox.hidden) closeLightbox();
  });
  // ---------- Cards ----------
  function removeCard(card) {
    cards = cards.filter((c) => c !== card);
    card.el.remove();
    updateButtons();
  }
  function createCard(data) {
    const el = document.createElement("div");
    el.className = "gen-card";
    const img = document.createElement("img");
    img.src = data.url;
    img.alt = "Generated image";
    img.title = "Click to enlarge";
    const reject = document.createElement("button");
    reject.type = "button";
    reject.className = "gen-card-reject";
    reject.title = "Reject";
    reject.setAttribute("aria-label", "Reject image");
    reject.innerHTML = CLOSE_SVG;
    const wrap = document.createElement("div");
    wrap.className = "autocomplete";
    const input = document.createElement("input");
    input.type = "text";
    input.placeholder = "tags";
    input.value = data.card_tags || "";
    const box = document.createElement("div");
    box.className = "suggestions";
    box.hidden = true;
    wrap.append(input, box);
    el.append(img, reject, wrap);
    const card = { id: data.id, el, input };
    img.addEventListener("click", () => openLightbox(data.url));
    reject.addEventListener("click", () => {
      removeCard(card);
      fetch(`/api/generate/${data.id}/discard`, { method: "POST" }).catch(() => {});
    });
    setupAutocomplete(input, box, commaTokenizer);
    cards.push(card);
    cardsEl.appendChild(el);
    updateButtons();
  }
  // ---------- Generation: prompts run one after another ----------
  async function generate() {
    if (running || !blocks.length) return;
    // Validate and snapshot every prompt before starting anything.
    const jobs = [];
    for (let i = 0; i < blocks.length; i++) {
      const b = blocks[i];
      const presets = effectivePresetIds(b);
      if (!b.tags.value.trim() && !presets.length && !b.loraSel.size) {
        showError(`Prompt ${i + 1}: enter at least one tag, preset, or Lora.`);
        b.tags.focus();
        return;
      }
      const width = Number(b.width.value);
      const height = Number(b.height.value);
      const inRange = (n) => n >= 64 && n <= MAX_DIM;
      if (b.size.value === "custom" && !(inRange(width) && inRange(height))) {
        showError(`Prompt ${i + 1}: enter a custom width and height between 64 and ${MAX_DIM}.`);
        b.width.focus();
        return;
      }
      jobs.push({
        index: i,
        tags: b.tags.value,
        presets,
        loras: [...b.loraSel],
        width,
        height,
        count: Math.min(MAX_BATCH, Math.max(1, parseInt(b.count.value, 10) || 1)),
      });
    }
    const total = jobs.reduce((n, j) => n + j.count, 0);
    showError("");
    setStatus("");
    running = true;
    cancelled = false;
    updateButtons();
    let done = 0;
    let failure = null;
    try {
      jobs: for (const job of jobs) {
        for (let i = 0; i < job.count; i++) {
          if (cancelled) break jobs;
          setStatus(
            `Prompt ${job.index + 1} of ${jobs.length}: image ${i + 1} of ${job.count} ` +
            `(${done + 1} of ${total} overall)\u2026`
          );
          controller = new AbortController();
          try {
            const res = await fetch("/api/generate", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({
                tags: job.tags,
                presets: job.presets,
                loras: job.loras,
                width: job.width,
                height: job.height,
              }),
              signal: controller.signal,
            });
            const data = await res.json().catch(() => ({}));
            if (!res.ok || data.error) {
              throw new Error(data.error || "Image generation failed.");
            }
            createCard(data);
            done++;
          } catch (err) {
            if (!(err.name === "AbortError" || cancelled)) {
              failure = err.message || "Image generation failed.";
            }
            break jobs;
          } finally {
            controller = null;
          }
        }
      }
    } finally {
      const wasCancelled = cancelled;
      running = false;
      controller = null;
      cancelled = false;
      updateButtons();
      if (failure) {
        showError(failure);
        setStatus(done ? `Generated ${done} of ${total} image(s) before the error.` : "");
      } else if (wasCancelled) {
        setStatus(`Canceled. ${done} of ${total} image(s) generated.`);
      } else {
        setStatus(`Generated ${done} image(s) across ${jobs.length} prompt(s).`);
      }
    }
  }
  cancelBtn.addEventListener("click", () => {
    if (!running) return;
    cancelled = true;
    updateButtons();
    setStatus("Canceling\u2026");
    if (controller) controller.abort();
    // Ask the SD server to stop the image it is currently rendering.
    fetch("/api/generate/cancel", { method: "POST" }).catch(() => {});
  });
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    generate();
  });
  addPromptBtn.addEventListener("click", () => addBlock(""));
  // Presets were added, removed, renamed, or made global/non-global.
  document.addEventListener("presets:changed", () => {
    blocks.forEach(renderBlockPresets);
    updateButtons();
  });
  // ---------- Saving the remaining cards ----------
  saveBtn.addEventListener("click", async () => {
    if (!cards.length || saving) return;
    const empty = cards.find((c) => !c.input.value.trim());
    if (empty) {
      showError("Every image needs at least one tag before it can be added.");
      empty.input.focus();
      return;
    }
    showError("");
    saving = true;
    updateButtons();
    try {
      const res = await fetch("/api/generate/save", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          items: cards.map((c) => ({ id: c.id, tags: c.input.value })),
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.error || "Could not add images to the gallery.");
      const errors = [];
      let saved = 0;
      for (const r of data.results) {
        if (r.media_id) {
          saved++;
          const card = cards.find((c) => c.id === r.id);
          if (card) removeCard(card);
        } else {
          errors.push(r.error);
        }
      }
      if (errors.length) showError(errors.join(" "));
      const label = saved === 1 ? "View item" : "View items";
      setStatus(`Added ${saved} image(s) to the gallery.`, data.view_url, label);
    } catch (err) {
      showError(err.message || "Could not add images to the gallery.");
    } finally {
      saving = false;
      updateButtons();
    }
  });
  // ---------- Init ----------
  addBlock(form.dataset.prefill || "");
  updateButtons();
})();