// Presets panel for the Generate page. Presets live on the server (per user);
// which ones are switched on is remembered in this browser.
(function () {
  const root = document.getElementById("presets");
  if (!root) return;
  const $ = (id) => document.getElementById(id);
  const listEl = $("preset-list");
  const emptyEl = $("preset-empty");
  const editor = $("preset-editor");
  const titleEl = $("preset-editor-title");
  const nameInput = $("preset-name");
  const tagsInput = $("preset-tags");
  const addToggle = $("preset-add");
  const errorEl = $("preset-error");
  const saveBtn = $("preset-save-btn");
  const toggleBtn = $("presets-toggle");
  const bodyEl = $("presets-body");
  const countEl = $("preset-count");
  const OPEN_KEY = "mt-presets-open";
  const STORAGE_KEY = "mt-enabled-presets";
  const JSON_HEADERS = { "Content-Type": "application/json" };
  let presets = [];
  let editingId = null;
  let enabled = loadEnabled();
  setupAutocomplete(tagsInput, $("preset-suggestions"), commaTokenizer);
  const editorLoras = new Set();
  const loraPicker = mountLoraPicker($("preset-loras"), editorLoras, () => tagsInput);
  function loadEnabled() {
    try {
      return new Set(JSON.parse(localStorage.getItem(STORAGE_KEY) || "[]"));
    } catch (e) {
      return new Set();
    }
  }
  function saveEnabled() {
    localStorage.setItem(STORAGE_KEY, JSON.stringify([...enabled]));
  }
  // Show/hide the preset list. Hidden presets that are ticked still apply.
  function setListOpen(open) {
    bodyEl.hidden = !open;
    toggleBtn.setAttribute("aria-expanded", String(open));
    toggleBtn.title = open ? "Hide preset list" : "Show preset list";
    try {
      localStorage.setItem(OPEN_KEY, open ? "1" : "0");
    } catch (e) { /* storage unavailable: just don't remember */ }
  }
  toggleBtn.addEventListener("click", () => setListOpen(bodyEl.hidden));
  setListOpen(localStorage.getItem(OPEN_KEY) !== "0");
  // Used by generate.js. "Enabled" presets are the global ones.
  window.getGlobalPresetIds = () =>
    presets.filter((p) => enabled.has(p.id)).map((p) => p.id);
  window.isGlobalPreset = (id) => enabled.has(id);
  window.getPresetInfo = () => presets.slice();
  function notifyChanged() {
    document.dispatchEvent(new Event("presets:changed"));
  }
  function showEditorError(message) {
    errorEl.textContent = message || "";
    errorEl.hidden = !message;
  }
  function sortPresets() {
    presets.sort((a, b) => a.name.localeCompare(b.name));
  }
  function button(text, onClick, extraClass) {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "preset-item-btn" + (extraClass ? " " + extraClass : "");
    b.textContent = text;
    b.addEventListener("click", onClick);
    return b;
  }
  function render() {
    listEl.innerHTML = "";
    emptyEl.hidden = presets.length > 0;
    countEl.textContent = presets.length ? `(${presets.length})` : "";
    presets.forEach((p) => {
      const li = document.createElement("li");
      const toggle = document.createElement("input");
      toggle.type = "checkbox";
      toggle.checked = enabled.has(p.id);
      toggle.title = "Apply to every prompt";
      toggle.addEventListener("change", () => {
        if (toggle.checked) enabled.add(p.id);
        else enabled.delete(p.id);
        saveEnabled();
        notifyChanged();
      });
      const name = document.createElement("span");
      name.className = "preset-name";
      name.textContent = p.name;
      const tags = document.createElement("span");
      tags.className = "preset-tags";
      tags.textContent = [...p.tags, ...p.loras.map((n) => `lora:${n}`)].join(", ");
      tags.title = tags.textContent;
      const flag = document.createElement("span");
      flag.className = "preset-flag";
      flag.textContent = p.add_to_cards ? "adds to cards" : "prompt only";
      flag.title = p.add_to_cards
        ? "Preset tags are saved on generated cards"
        : "Preset tags are only sent in the prompt";
      const actions = document.createElement("span");
      actions.className = "preset-actions";
      actions.append(
        button("Edit", () => openEditor(p)),
        button("Delete", () => deletePreset(p), "danger"),
      );
      li.append(toggle, name, tags, flag, actions);
      listEl.appendChild(li);
    });
    notifyChanged();
  }
  function openEditor(preset) {
    editingId = preset ? preset.id : null;
    titleEl.textContent = preset ? "Edit preset" : "New preset";
    nameInput.value = preset ? preset.name : "";
    tagsInput.value = preset ? preset.tags.join(", ") : "";
    addToggle.checked = preset ? preset.add_to_cards : false;
    showEditorError("");
    editor.hidden = false;
    nameInput.focus();
    editorLoras.clear();
    (preset ? preset.loras : []).forEach((n) => editorLoras.add(n));
    loraPicker.render();
    editor.scrollIntoView({ block: "nearest" });
  }
  function closeEditor() {
    editor.hidden = true;
    editingId = null;
  }
  saveBtn.addEventListener("click", async () => {
    const payload = {
      name: nameInput.value.trim(),
      tags: tagsInput.value,
      loras: [...editorLoras],
      add_to_cards: addToggle.checked,
    };
    if (!payload.name) return showEditorError("Please give the preset a name.");
    if (!payload.tags.trim() && !payload.loras.length) {
      return showEditorError("A preset needs at least one tag or Lora.");
    }
    saveBtn.disabled = true;
    try {
      const res = await fetch(editingId ? `/api/presets/${editingId}` : "/api/presets", {
        method: editingId ? "PUT" : "POST",
        headers: JSON_HEADERS,
        body: JSON.stringify(payload),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.error || "Could not save the preset.");
      const saved = data.preset;
      if (editingId) {
        presets = presets.map((p) => (p.id === saved.id ? saved : p));
      } else {
        presets.push(saved);
        enabled.add(saved.id);   // new presets start switched on
        saveEnabled();
      }
      sortPresets();
      closeEditor();
      render();
    } catch (err) {
      showEditorError(err.message);
    } finally {
      saveBtn.disabled = false;
    }
  });
  async function deletePreset(preset) {
    if (!confirm(`Delete the preset "${preset.name}"?`)) return;
    const res = await fetch(`/api/presets/${preset.id}`, { method: "DELETE" });
    if (!res.ok) {
      alert("Could not delete the preset.");
      return;
    }
    presets = presets.filter((p) => p.id !== preset.id);
    if (enabled.delete(preset.id)) saveEnabled();
    if (editingId === preset.id) closeEditor();
    render();
  }
  $("preset-new-btn").addEventListener("click", () => openEditor(null));
  $("preset-cancel-btn").addEventListener("click", closeEditor);
  async function load() {
    const res = await fetch("/api/presets");
    if (!res.ok) return;
    const data = await res.json();
    presets = data.presets || [];
    sortPresets();
    render();
  }
  load();
})();