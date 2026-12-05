// Generic autocomplete: attaches tag suggestions (with counts) to a text input.
function setupAutocomplete(input, box, tokenizer) {
  if (!input || !box) return;
  let timer = null;
  let items = [];
  let activeIndex = -1;
  function hide() {
    box.hidden = true;
    box.innerHTML = "";
    items = [];
    activeIndex = -1;
  }
  function insert(name) {
    const tok = tokenizer.getToken(input);
    const prefix = input.value.slice(0, tok.start) + tok.leading;
    const rest = input.value.slice(tok.end).replace(/^\s*/, "");
    input.value = prefix + name + tokenizer.separator + rest;
    input.dispatchEvent(new Event("change"));   // lets auto-growing inputs resize
    input.focus();
    hide();
  }
  function render() {
    box.innerHTML = "";
    items.forEach((item, i) => {
      const div = document.createElement("div");
      div.className = "suggestion" + (i === activeIndex ? " active" : "");
      const pill = document.createElement("span");
      pill.className = "pill";
      pill.textContent = item.name;
      if (item.color) pill.style.color = item.color;
      const count = document.createElement("span");
      count.className = "sugg-count";
      count.textContent = item.count;
      div.append(pill, count);
      div.addEventListener("mousedown", (e) => { e.preventDefault(); insert(item.name); });
      box.appendChild(div);
    });
    box.hidden = items.length === 0;
  }
  input.addEventListener("input", () => {
    clearTimeout(timer);
    timer = setTimeout(async () => {
      const tok = tokenizer.getToken(input);
      if (!tok.text || tok.skip) return hide();
      const res = await fetch(`/api/tags?q=${encodeURIComponent(tok.text)}`);
      items = await res.json();
      activeIndex = -1;
      render();
    }, 150);
  });
  input.addEventListener("keydown", (e) => {
    if (box.hidden) return;
    if (e.key === "ArrowDown") {
      e.preventDefault();
      activeIndex = (activeIndex + 1) % items.length;
      render();
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      activeIndex = (activeIndex - 1 + items.length) % items.length;
      render();
    } else if (e.key === "Enter" && activeIndex >= 0) {
      e.preventDefault();
      insert(items[activeIndex].name);
    } else if (e.key === "Escape") {
      hide();
    }
  });
  input.addEventListener("blur", hide);
}
// Tokenizer for comma-separated tag inputs (upload / edit-tags forms)
const commaTokenizer = {
  separator: ", ",
  getToken(input) {
    const pos = input.selectionStart;
    const before = input.value.slice(0, pos);
    const start = before.lastIndexOf(",") + 1;
    const raw = before.slice(start);
    const leadingSpace = raw.match(/^\s*/)[0];
    return { start: start + leadingSpace.length, end: pos, text: raw.trim(), leading: "" };
  },
};
// Tokenizer for the boolean search box: splits on whitespace/parentheses,
// skips suggesting on operators and before:/after: filters.
const searchTokenizer = {
  separator: " ",
  getToken(input) {
    const pos = input.selectionStart;
    const before = input.value.slice(0, pos);
    const boundary = Math.max(before.lastIndexOf(" "), before.lastIndexOf("("));
    const raw = before.slice(boundary + 1);
    const lower = raw.toLowerCase();
    if (lower.startsWith("before:") || lower.startsWith("after:") ||
        ["or", "and", "not"].includes(lower)) {
      return { start: boundary + 1, end: pos, text: "", leading: "", skip: true };
    }
    const leading = raw.startsWith("-") ? "-" : "";
    return { start: boundary + 1, end: pos, text: raw.slice(leading.length), leading };
  },
};
setupAutocomplete(document.getElementById("tags"), document.getElementById("suggestions"), commaTokenizer);
setupAutocomplete(document.getElementById("search-q"), document.getElementById("search-suggestions"), searchTokenizer);

// ---------- Auto-tagging ("Suggest Tags") ----------
// Normalizes a tag the same way the server does (lowercase, underscores for
// spaces) so duplicates are detected regardless of how they were typed.
function normalizeTagName(name) {
  return name.trim().toLowerCase().replace(/\s+/g, "_");
}
// Set of tags currently present in a comma-separated input.
function existingTagNames(input) {
  return new Set(
    input.value.split(",").map(normalizeTagName).filter(Boolean)
  );
}
// Generic wiring for a "Suggest Tags" button: shows a spinner while the
// provided async `fetchSuggestions` resolves, then renders dismissible
// suggestion pills that insert themselves into `input` when clicked.
function setupSuggestTags(button, input, box, fetchSuggestions) {
  if (!button || !input || !box) return;
  button.addEventListener("click", async () => {
    button.disabled = true;
    button.classList.add("loading");
    try {
      const tags = await fetchSuggestions();
      renderSuggestedTags(tags, input, box);
    } catch (err) {
      box.innerHTML = "";
      const msg = document.createElement("span");
      msg.className = "suggest-error";
      msg.textContent = (err && err.message) || "Failed to get suggestions";
      box.appendChild(msg);
      box.hidden = false;
    } finally {
      button.disabled = false;
      button.classList.remove("loading");
    }
  });
}
function renderSuggestedTags(tags, input, box) {
  box.innerHTML = "";
  // Drop suggestions already on the item (or already typed in the input),
  // and drop duplicates within the suggestion list itself.
  const existing = existingTagNames(input);
  const fresh = [];
  (tags || []).forEach((t) => {
    const name = normalizeTagName(t);
    if (name && !existing.has(name) && !fresh.includes(name)) fresh.push(name);
  });
  if (!fresh.length) {
    const msg = document.createElement("span");
    msg.className = "suggest-error";
    msg.textContent = "No new suggestions.";
    box.appendChild(msg);
    box.hidden = false;
    return;
  }
  fresh.forEach((tag) => {
    const pill = document.createElement("span");
    pill.className = "suggested-tag";
    const label = document.createElement("span");
    label.className = "suggested-tag-label";
    label.textContent = tag;
    const remove = document.createElement("span");
    remove.className = "suggested-tag-remove";
    remove.innerHTML = "&times;";
    pill.append(label, remove);
    label.addEventListener("click", () => {
      addTagToInput(input, tag);
      pill.remove();
      if (!box.children.length) box.hidden = true;
    });
    remove.addEventListener("click", (e) => {
      e.stopPropagation();
      pill.remove();
      if (!box.children.length) box.hidden = true;
    });
    box.appendChild(pill);
  });
  box.hidden = false;
}
// Appends `tag` to a comma-separated tags input, inserting separating commas
// automatically so multiple suggestions can be added back-to-back. Skips the
// tag if it is already present.
function addTagToInput(input, tag) {
  const name = normalizeTagName(tag);
  if (!name) return;
  if (existingTagNames(input).has(name)) {
    input.focus();
    return;
  }
  const val = input.value.trim();
  if (val === "") {
    input.value = name + ", ";
  } else {
    input.value = val.replace(/,\s*$/, "") + ", " + name + ", ";
  }
  input.dispatchEvent(new Event("change"));   // lets auto-growing inputs resize
  input.focus();
}