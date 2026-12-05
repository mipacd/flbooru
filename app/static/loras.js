// Shared Lora library, UI-only aliases, an "Add Lora" modal, and a compact
// picker used by prompt blocks and the preset editor.
(function () {
  const ALIAS_KEY = "mt-lora-aliases";
  const CLOSE_SVG =
    '<svg viewBox="0 0 24 24" width="14" height="14" aria-hidden="true">' +
    '<path d="M6 6 L18 18 M18 6 L6 18" stroke="currentColor" ' +
    'stroke-width="2.5" stroke-linecap="round"/></svg>';
  let loras = [];
  let loaded = false;
  let loading = false;
  let error = "";
  let aliases = loadAliases();   // UI only: name -> alias, never sent to the server
  // ---------- DOM helpers ----------
  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined) n.textContent = text;
    return n;
  }
  function btn(text, cls, onClick) {
    const b = el("button", cls, text);
    b.type = "button";
    b.addEventListener("click", onClick);
    return b;
  }
  function checkbox(checked, onChange) {
    const c = document.createElement("input");
    c.type = "checkbox";
    c.checked = checked;
    c.addEventListener("change", () => onChange(c.checked));
    return c;
  }
  // ---------- Data ----------
  function loadAliases() {
    try {
      return JSON.parse(localStorage.getItem(ALIAS_KEY) || "{}") || {};
    } catch (e) {
      return {};
    }
  }
  function saveAliases() {
    localStorage.setItem(ALIAS_KEY, JSON.stringify(aliases));
  }
  function notify() {
    document.dispatchEvent(new Event("loras:changed"));
  }
  async function load(refresh) {
    loading = true;
    error = "";
    notify();
    try {
      const res = await fetch(refresh ? "/api/loras/refresh" : "/api/loras",
                              { method: refresh ? "POST" : "GET" });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.error || "Could not load Loras.");
      loras = data.loras || [];
      loaded = true;
    } catch (err) {
      error = err.message || "Could not load Loras.";
    } finally {
      loading = false;
      notify();
    }
  }
  window.LoraLibrary = {
    list: () => loras.slice(),
    state: () => ({ loading, error, loaded }),
    displayName: (name) => aliases[name] || name,
    setAlias(name, alias) {
      const clean = String(alias || "").trim().slice(0, 64);
      if (clean && clean !== name) aliases[name] = clean;
      else delete aliases[name];
      saveAliases();
      notify();
    },
    ensureLoaded() {
      if (!loaded && !loading) load(false);
    },
    refresh() {
      load(true);
    },
  };
  // ---------- Modal ----------
  const modal = {
    root: null,
    ctx: null,                       // { selected, getTagsInput, onApply }
    checkedLoras: new Set(),         // Loras ticked in this session of the modal
    checkedTags: new Set(),         // suggested tags ticked
    openRows: new Set(),             // Loras whose tag dropdown is expanded
    editing: null,                   // Lora whose alias is being edited
    search: null, list: null, status: null,
    count: null, refresh: null, apply: null,
  };
  function buildModal() {
    const root = el("div", "lora-modal-backdrop");
    root.hidden = true;
    const dialog = el("div", "lora-modal");
    dialog.setAttribute("role", "dialog");
    dialog.setAttribute("aria-modal", "true");
    dialog.setAttribute("aria-label", "Add Loras");
    const header = el("div", "lora-modal-header");
    const title = el("h3", "", "Add Loras");
    modal.refresh = btn("Refresh", "lora-btn", () => window.LoraLibrary.refresh());
    const close = btn("", "lora-modal-close", closeModal);
    close.innerHTML = CLOSE_SVG;
    close.setAttribute("aria-label", "Close");
    header.append(title, modal.refresh, close);
    const searchWrap = el("div", "lora-modal-search");
    modal.search = el("input");
    modal.search.type = "text";
    modal.search.placeholder = "Search Loras\u2026";
    modal.search.addEventListener("input", renderList);
    searchWrap.appendChild(modal.search);
    modal.status = el("div", "hint lora-modal-status");
    modal.list = el("div", "lora-list");
    const footer = el("div", "lora-modal-footer");
    modal.count = el("span", "hint");
    const cancel = btn("Cancel", "lora-btn", closeModal);
    modal.apply = btn("Apply", "lora-btn lora-btn-primary", applySelection);
    footer.append(modal.count, cancel, modal.apply);
    dialog.append(header, searchWrap, modal.status, modal.list, footer);
    root.appendChild(dialog);
    document.body.appendChild(root);
    root.addEventListener("click", (e) => {
      if (e.target === root) closeModal();
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && !root.hidden) closeModal();
    });
    modal.root = root;
  }
  function openModal(ctx) {
    if (!modal.root) buildModal();
    modal.ctx = ctx;
    modal.checkedLoras.clear();
    modal.checkedTags.clear();
    modal.openRows.clear();
    modal.editing = null;
    modal.search.value = "";
    modal.root.hidden = false;
    window.LoraLibrary.ensureLoaded();
    renderList();
    modal.search.focus();
  }
  function closeModal() {
    if (!modal.root) return;
    modal.root.hidden = true;
    modal.ctx = null;
  }
  function updateFooter() {
    const n = modal.checkedLoras.size;
    const t = modal.checkedTags.size;
    modal.count.textContent = `${n} Lora(s), ${t} tag(s) selected`;
    modal.apply.disabled = !n && !t;
  }
  function renderList() {
    if (!modal.root) return;
    const { loading: busy, error: err, loaded: ready } = window.LoraLibrary.state();
    modal.refresh.disabled = busy;
    modal.refresh.textContent = busy ? "Refreshing\u2026" : "Refresh";
    const message = err || (busy && !loras.length ? "Loading Loras\u2026" : "");
    modal.status.textContent = message;
    modal.status.hidden = !message;
    modal.status.classList.toggle("suggest-error", !!err);
    const q = modal.search.value.trim().toLowerCase();
    const shown = window.LoraLibrary.list().filter((l) => {
      if (!q) return true;
      return l.name.toLowerCase().includes(q) ||
             window.LoraLibrary.displayName(l.name).toLowerCase().includes(q);
    });
    const scroll = modal.list.scrollTop;   // keep position when a row expands
    modal.list.innerHTML = "";
    if (!shown.length && ready && !busy) {
      modal.list.appendChild(el("p", "hint",
        q ? "No Loras match your search." : "No Loras available."));
    }
    shown.forEach((lora) => modal.list.appendChild(loraRow(lora)));
    modal.list.scrollTop = scroll;
    updateFooter();
  }
  function loraRow(lora) {
    const row = el("div", "lora-row");
    const head = el("div", "lora-row-head");
    const cb = checkbox(modal.checkedLoras.has(lora.name), (on) => {
      if (on) modal.checkedLoras.add(lora.name);
      else modal.checkedLoras.delete(lora.name);
      updateFooter();
    });
    const name = el("span", "lora-row-name");
    name.appendChild(document.createTextNode(window.LoraLibrary.displayName(lora.name)));
    if (aliases[lora.name]) {
      name.appendChild(el("span", "lora-row-orig", `(${lora.name})`));
    }
    const rename = btn("Rename", "lora-btn", () => {
      modal.editing = lora.name;
      renderList();
    });
    head.append(cb, name, rename);
    if (lora.tags.length) {
      const open = modal.openRows.has(lora.name);
      head.appendChild(btn(open ? "Tags \u25B4" : "Tags \u25BE", "lora-btn", () => {
        if (open) modal.openRows.delete(lora.name);
        else modal.openRows.add(lora.name);
        renderList();
      }));
    }
    row.appendChild(head);
    if (modal.editing === lora.name) row.appendChild(renameForm(lora));
    if (modal.openRows.has(lora.name) && lora.tags.length) row.appendChild(tagBox(lora, cb));
    return row;
  }
  function renameForm(lora) {
    const wrap = el("div", "lora-rename");
    const input = el("input");
    input.type = "text";
    input.maxLength = 64;
    input.placeholder = lora.name;
    input.value = window.LoraLibrary.displayName(lora.name);
    const save = () => {
      modal.editing = null;
      window.LoraLibrary.setAlias(lora.name, input.value);
    };
    const cancel = () => {
      modal.editing = null;
      renderList();
    };
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        save();
      } else if (e.key === "Escape") {
        e.stopPropagation();   // don't close the whole modal
        cancel();
      }
    });
    wrap.append(
      input,
      btn("Save", "lora-btn", save),
      btn("Reset", "lora-btn", () => { input.value = ""; save(); }),
      btn("Cancel", "lora-btn", cancel),
    );
    setTimeout(() => { input.focus(); input.select(); }, 0);
    return wrap;
  }
  function tagBox(lora, loraCheckbox) {
    const box = el("div", "lora-tags");
    lora.tags.forEach((tag) => {
      const label = el("label", "lora-tag");
      const cb = checkbox(modal.checkedTags.has(tag), (on) => {
        if (on) {
          modal.checkedTags.add(tag);
          // Picking one of a Lora's tags implies using that Lora.
          if (!modal.checkedLoras.has(lora.name)) {
            modal.checkedLoras.add(lora.name);
            loraCheckbox.checked = true;
          }
        } else {
          modal.checkedTags.delete(tag);
        }
        updateFooter();
      });
      label.append(cb, document.createTextNode(tag));
      box.appendChild(label);
    });
    return box;
  }
  function applySelection() {
    const ctx = modal.ctx;
    if (!ctx) return;
    modal.checkedLoras.forEach((name) => ctx.selected.add(name));
    const input = ctx.getTagsInput();
    if (input) modal.checkedTags.forEach((tag) => addTagToInput(input, tag));
    closeModal();
    ctx.onApply();
  }
  // Keep an open modal in sync when the library or aliases change.
  document.addEventListener("loras:changed", () => {
    if (modal.root && !modal.root.hidden) renderList();
  });
  // ---------- Picker ----------
  // container:    element to render into
  // selected:     Set of real Lora names (mutated in place)
  // getTagsInput: () => the tag input that suggested tags are added to
  window.mountLoraPicker = function (container, selected, getTagsInput) {
    container.classList.add("lora-picker");
    function render() {
      if (!container.isConnected) return;
      container.innerHTML = "";
      [...selected].sort((a, b) => a.localeCompare(b)).forEach((name) => {
        const chip = el("span", "lora-chip");
        chip.title = name;
        chip.appendChild(document.createTextNode(window.LoraLibrary.displayName(name)));
        const remove = btn("", "lora-chip-remove", () => {
          selected.delete(name);
          render();
        });
        remove.innerHTML = CLOSE_SVG;
        remove.setAttribute("aria-label", `Remove ${name}`);
        chip.appendChild(remove);
        container.appendChild(chip);
      });
      if (!selected.size) container.appendChild(el("span", "hint", "No Loras added."));
      container.appendChild(btn("Add Lora", "lora-btn", () =>
        openModal({ selected, getTagsInput, onApply: render })));
    }
    document.addEventListener("loras:changed", render);
    render();
    window.LoraLibrary.ensureLoaded();
    return { render };
  };
})();