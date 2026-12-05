(function () {
  const grid = document.getElementById("grid");
  if (!grid) return;
  const packed = grid.dataset.packed === "true";
  const infinite = grid.dataset.mode === "infinite";
  const GAP = 12;
  const MIN_COL = 200;
  // ---------- Packed (masonry) layout ----------
  // Places each thumbnail in the currently shortest column, across all loaded items.
  function layoutPacked() {
    const width = grid.clientWidth;
    const cols = Math.max(1, Math.floor((width + GAP) / (MIN_COL + GAP)));
    const colWidth = (width - GAP * (cols - 1)) / cols;
    const heights = new Array(cols).fill(0);
    grid.querySelectorAll(".thumb").forEach((el) => {
      const h = colWidth * (Number(el.dataset.ratio) || 1);
      let col = 0;
      for (let i = 1; i < cols; i++) {
        if (heights[i] < heights[col]) col = i;
      }
      el.style.width = `${colWidth}px`;
      el.style.height = `${h}px`;
      el.style.left = `${col * (colWidth + GAP)}px`;
      el.style.top = `${heights[col]}px`;
      heights[col] += h + GAP;
    });
    grid.style.height = `${Math.max(0, Math.max(...heights) - GAP)}px`;
  }
  // ---------- Virtualization (unload far-away content) ----------
  function unloadEl(el) {
    if (el.dataset.unloaded) return;
    el._content = el.innerHTML;
    const height = el.offsetHeight;
    el.innerHTML = "";
    if (!packed) {
      // Non-packed chunks need a placeholder to keep their height.
      // Packed thumbnails keep their explicit height via inline style.
      const placeholder = document.createElement("div");
      placeholder.className = "grid-chunk-placeholder";
      placeholder.style.height = `${height}px`;
      el.appendChild(placeholder);
    }
    el.dataset.unloaded = "1";
  }
  function restoreEl(el) {
    if (!el.dataset.unloaded) return;
    el.innerHTML = el._content;
    delete el.dataset.unloaded;
  }
  function observeVirtual(el) {
    const io = new IntersectionObserver((records) => {
      records.forEach((record) => {
        if (record.isIntersecting) {
          restoreEl(el);
          return;
        }
        const rect = record.boundingClientRect;
        if (rect.bottom < -2000 || rect.top > window.innerHeight + 2000) {
          unloadEl(el);
        }
      });
    }, { rootMargin: "1000px 0px" });
    io.observe(el);
  }
  // ---------- Markup for infinite-scroll items ----------
  function escapeHtml(s) {
    return String(s).replace(/[&<>"']/g, (c) => (
      { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]
    ));
  }
  function pillHtml(tag) {
    const cls = tag.color ? "pill pill-colored" : "pill";
    const style = tag.color ? ` style="color: ${escapeHtml(tag.color)}"` : "";
    return `<span class="${cls}"${style}>${escapeHtml(tag.name)}</span>`;
  }
  function thumbHtml(item) {
    const badge = item.is_video ? '<span class="badge">&#9654;</span>' : "";
    const tooltipTags = item.tags.length
      ? item.tags.map(pillHtml).join("")
      : '<span class="no-tags">No tags</span>';
    return `
      <div class="thumb" data-ratio="${item.ratio}">
        <a href="${item.item_url}">
          <img src="${item.thumb_url}" alt="" loading="lazy">
        </a>
        ${badge}
        <div class="tooltip">${tooltipTags}</div>
      </div>`;
  }
  function appendChunk(items) {
    const wrapper = document.createElement("div");
    wrapper.className = "grid-chunk" + (packed ? " packed" : "");
    wrapper.innerHTML = items.map(thumbHtml).join("");
    grid.appendChild(wrapper);
    if (packed) {
      wrapper.querySelectorAll(".thumb").forEach(observeVirtual);
      layoutPacked();
    } else {
      observeVirtual(wrapper);
    }
  }
  // ---------- Initial setup ----------
  if (packed) layoutPacked();
  window.addEventListener("resize", () => {
    if (packed) requestAnimationFrame(layoutPacked);
  });
  if (!infinite) return;
  const status = document.getElementById("infinite-status");
  const params = new URLSearchParams(window.location.search);
  const tag = params.get("tag") || "";
  const q = params.get("q") || "";
  const favorites = grid.dataset.favorites === "true";
  let nextChunk = 1;
  let loading = false;
  let hasMore = status.dataset.hasMore === "true";
  async function loadMore() {
    if (loading || !hasMore) return;
    loading = true;
    const url = `/api/media?chunk=${nextChunk}&tag=${encodeURIComponent(tag)}&q=${encodeURIComponent(q)}&favorites=${favorites ? 1 : 0}`;
    const res = await fetch(url);
    const data = await res.json();
    if (data.items && data.items.length) {
      appendChunk(data.items);
      nextChunk += 1;
    }
    hasMore = !!data.has_more;
    loading = false;
    if (!hasMore) {
      status.textContent = "You've reached the end.";
    } else {
      checkScroll();
    }
  }
  function checkScroll() {
    if (!hasMore || loading) return;
    const remaining = document.body.scrollHeight - (window.scrollY + window.innerHeight);
    if (remaining < 800) loadMore();
  }
  // Observe the initial items (per thumbnail when packed, per chunk otherwise)
  grid.querySelectorAll(packed ? ".thumb" : ".grid-chunk").forEach(observeVirtual);
  window.addEventListener("scroll", checkScroll);
  window.addEventListener("resize", checkScroll);
  if (!hasMore) {
    status.textContent = "You've reached the end.";
  } else {
    checkScroll();
  }
})();