// A disclosure that shows rows of a table: the button names them with
// `data-aa-rows`, the rows carry the same name in `data-aa-row-of`.
document.addEventListener("click", function (event) {
  var button = event.target.closest("[data-aa-rows]");
  if (!button) return;
  var open = button.getAttribute("aria-expanded") !== "true";
  button.setAttribute("aria-expanded", String(open));
  document.querySelectorAll('[data-aa-row-of="' + button.dataset.aaRows + '"]').forEach(function (row) {
    row.hidden = !open;
  });
});

// "/" focuses the search box, unless one is typing somewhere already.
document.addEventListener("keydown", function (event) {
  var field = document.querySelector("[data-aa-search]");
  var typing = event.target.closest("input, textarea, select, [contenteditable]");
  if (event.key !== "/" || !field || typing || event.metaKey || event.ctrlKey) return;
  event.preventDefault();
  field.focus();
});
