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

// Tabs whose panels are all on the page (`data-aa-tabs` on the list,
// `data-aa-tab` naming each tab's panel) switch without a reload. Each tab
// is still a link naming the choice (?pages=entry): the address follows it,
// and so do the page's other links and forms, so a reload or a filter keeps
// the tab.
function withParam(address, key, value) {
  var url = new URL(address, location.href);
  if (value) url.searchParams.set(key, value);
  else url.searchParams.delete(key);
  return url.pathname + url.search;
}

document.addEventListener("click", function (event) {
  var tab = event.target.closest("[data-aa-tab]");
  if (!tab || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey) return;
  event.preventDefault();
  var list = tab.closest("[data-aa-tabs]");
  list.querySelectorAll("[data-aa-tab]").forEach(function (other) {
    if (other === tab) other.setAttribute("aria-current", "true");
    else other.removeAttribute("aria-current");
    document.getElementById(other.dataset.aaTab).hidden = other !== tab;
  });
  var key = list.dataset.aaTabs;
  var value = new URL(tab.href).searchParams.get(key);
  history.replaceState(null, "", tab.href);
  document.querySelectorAll("a[href]").forEach(function (link) {
    if (link.pathname === location.pathname && !list.contains(link)) {
      link.setAttribute("href", withParam(link.href, key, value));
    }
  });
  document.querySelectorAll('input[name="next"]').forEach(function (input) {
    input.value = withParam(input.value, key, value);
  });
  document.querySelectorAll('form[method="get"]').forEach(function (form) {
    var input = form.querySelector('input[type="hidden"][name="' + key + '"]');
    if (!value) { if (input) input.remove(); return; }
    if (!input) {
      input = document.createElement("input");
      input.type = "hidden";
      input.name = key;
      form.prepend(input);
    }
    input.value = value;
  });
});

// A copy button (`data-aa-copy`) puts the text before it on the clipboard.
document.addEventListener("click", function (event) {
  var button = event.target.closest("[data-aa-copy]");
  if (!button) return;
  navigator.clipboard.writeText(button.previousElementSibling.textContent).then(function () {
    button.lastChild.textContent = " Copied";
    setTimeout(function () { button.lastChild.textContent = " Copy"; }, 2000);
  });
});
