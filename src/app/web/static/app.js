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

// A page that refreshes itself (`data-aa-refresh`, in seconds) asks for
// itself again and replaces what is inside `data-aa-live`: no reload, no
// lost scroll. Not while the tab is hidden; at once when it shows again.
(function () {
  var live = document.querySelector("[data-aa-live][data-aa-refresh]");
  if (!live) return;
  function refresh() {
    if (document.hidden) return;
    fetch(location.href, { credentials: "same-origin" })
      .then(function (response) { return response.ok ? response.text() : null; })
      .then(function (html) {
        if (!html) return;
        var fresh = new DOMParser().parseFromString(html, "text/html").getElementById(live.id);
        if (fresh) live.innerHTML = fresh.innerHTML;
      })
      .catch(function () {}); // offline for a moment: the next turn tries again
  }
  setInterval(refresh, Number(live.dataset.aaRefresh) * 1000);
  document.addEventListener("visibilitychange", refresh);
})();

// "More projects" in the menu opens the panel of the projects the menu
// leaves out (`#more-projects`, a popover), beside the menu, its filter
// focused.
(function () {
  const panel = document.getElementById("more-projects");
  const link = document.querySelector('.ads-nav a[href="#more-projects"]');
  if (!panel || !link) return;
  const filter = panel.querySelector("[data-aa-filter]");
  const rows = [...panel.querySelectorAll("li")];
  const none = panel.querySelector("[data-aa-filter-none]");
  const gap = 8;
  link.setAttribute("aria-haspopup", "true");
  link.setAttribute("aria-controls", panel.id);
  link.setAttribute("aria-expanded", "false");

  // A click on the link while the panel is open first closes it, as any
  // click outside a popover does: the click mustn't open it again.
  let closedAt = 0;
  link.addEventListener("click", (event) => {
    event.preventDefault();
    if (performance.now() - closedAt < 300) return;
    // Beside the menu; folded, beside the rail it folds back to: the panel
    // is drawn above the page, so it doesn't keep the menu open.
    const sidebar = link.closest(".ads-sidebar");
    const left = sidebar.getBoundingClientRect().left;
    const edge = sidebar.closest(".ads-app--folded")
      ? left + remToPx(getComputedStyle(sidebar).getPropertyValue("--ads-sidebar-folded"))
      : sidebar.getBoundingClientRect().right;
    panel.showPopover();
    const box = panel.getBoundingClientRect();
    const top = link.getBoundingClientRect().top;
    panel.style.top = `${Math.max(gap, Math.min(top, innerHeight - box.height - gap))}px`;
    panel.style.left = `${Math.max(gap, Math.min(edge + gap, innerWidth - box.width - gap))}px`;
  });
  panel.addEventListener("toggle", (event) => {
    const open = event.newState === "open";
    link.setAttribute("aria-expanded", String(open));
    if (open) {
      filter.focus();
    } else {
      closedAt = performance.now();
    }
  });

  filter.addEventListener("input", () => {
    const words = filter.value.trim().toLowerCase();
    let shown = 0;
    for (const row of rows) {
      row.hidden = !row.textContent.toLowerCase().includes(words);
      if (!row.hidden) shown += 1;
    }
    none.hidden = shown > 0;
  });
  // Escape closes the panel at once (in a search box, it would first
  // clear the text); Enter opens the first project left.
  filter.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      event.preventDefault();
      panel.hidePopover();
      link.focus();
    } else if (event.key === "Enter") {
      event.preventDefault();
      rows.find((row) => !row.hidden)?.querySelector("a").click();
    }
  });

  function remToPx(value) {
    return parseFloat(value) * parseFloat(getComputedStyle(document.documentElement).fontSize);
  }
})();
