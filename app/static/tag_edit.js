(function () {
  const select = document.getElementById("category-select");
  const newName = document.getElementById("new-category");
  const color = document.getElementById("category-color");
  const preview = document.getElementById("color-preview");
  if (!select) return;
  function syncPreview() { preview.style.color = color.value; }
  // Picking an existing category shows its current color in the picker.
  select.addEventListener("change", () => {
    const opt = select.options[select.selectedIndex];
    if (opt && opt.dataset.color) color.value = opt.dataset.color;
    if (select.value) newName.value = "";
    syncPreview();
  });
  // Typing a new category name wins over the dropdown.
  newName.addEventListener("input", () => {
    if (newName.value.trim()) select.value = "";
  });
  color.addEventListener("input", syncPreview);
  setupAutocomplete(
    document.getElementById("implied-tags"),
    document.getElementById("implied-suggestions"),
    commaTokenizer
  );
})();