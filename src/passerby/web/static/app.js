// A disclosure that shows rows of a table: the button names them with
// `data-aa-rows`, the rows carry the same name in `data-aa-row-of`.
document.addEventListener("click", function (event) {
  var button = event.target.closest("[data-aa-rows]");
  if (!button) return;
  var open = button.getAttribute("aria-expanded") !== "true";
  button.setAttribute("aria-expanded", String(open));
  document
    .querySelectorAll('[data-aa-row-of="' + button.dataset.aaRows + '"]')
    .forEach(function (row) {
      row.hidden = !open;
    });
});

// "/" focuses the search box, unless one is typing somewhere already;
// ⌘K (Ctrl K elsewhere) wherever one is.
document.addEventListener("keydown", function (event) {
  var field = document.querySelector("[data-aa-search]");
  if (!field) return;
  var typing = event.target.closest(
    "input, textarea, select, [contenteditable]",
  );
  var slash = event.key === "/" && !typing && !event.metaKey && !event.ctrlKey;
  var k =
    event.key.toLowerCase() === "k" &&
    (event.metaKey || event.ctrlKey) &&
    !event.altKey;
  if (!slash && !k) return;
  event.preventDefault();
  field.focus();
  field.select();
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
  if (
    !tab ||
    event.button !== 0 ||
    event.metaKey ||
    event.ctrlKey ||
    event.shiftKey
  )
    return;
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
    if (!value) {
      if (input) input.remove();
      return;
    }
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
  navigator.clipboard
    .writeText(button.previousElementSibling.textContent)
    .then(function () {
      button.lastChild.textContent = " Copied";
      setTimeout(function () {
        button.lastChild.textContent = " Copy";
      }, 2000);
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
      .then(function (response) {
        return response.ok ? response.text() : null;
      })
      .then(function (html) {
        if (!html) return;
        var fresh = new DOMParser()
          .parseFromString(html, "text/html")
          .getElementById(live.id);
        if (fresh) live.innerHTML = fresh.innerHTML;
      })
      .catch(function () {}); // offline for a moment: the next turn tries again
  }
  setInterval(refresh, Number(live.dataset.aaRefresh) * 1000);
  document.addEventListener("visibilitychange", refresh);
})();

// "More projects" in the menu opens the panel of the projects the menu
// leaves out (`data-aa-more`, a popover; the link names its id), beside
// the menu, its filter focused.
(function () {
  const panel = document.querySelector("[data-aa-more]");
  const link =
    panel && document.querySelector(`.abl-nav a[href="#${panel.id}"]`);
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
    const sidebar = link.closest(".abl-sidebar");
    const left = sidebar.getBoundingClientRect().left;
    const edge = sidebar.closest(".abl-app--folded")
      ? left + foldedWidth(sidebar)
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
      rows
        .find((row) => !row.hidden)
        ?.querySelector("a")
        .click();
    }
  });

  // The rail's width, in whatever unit the theme gives it: measured.
  function foldedWidth(sidebar) {
    const probe = document.createElement("div");
    probe.style.cssText =
      "position: absolute; visibility: hidden; width: var(--abl-sidebar-folded)";
    sidebar.append(probe);
    const width = probe.getBoundingClientRect().width;
    probe.remove();
    return width;
  }
})();

// The search box is a quick finder: as one types, the projects (by name,
// hostname or label, `/projects/finder.json`, fetched on first use) and the menu's
// pages that match, in a list under it. Arrows choose, Enter opens the one
// chosen (or, with none, the search page), Escape closes the list.
(function () {
  const form = document.querySelector("[data-aa-finder]");
  if (!form) return;
  const field = form.querySelector("[data-aa-search]");
  const list = form.querySelector("#finder");
  const most = 8;
  const mac = /Mac|iPhone|iPad/.test(navigator.platform);
  field.placeholder = `Search   ${mac ? "⌘K" : "Ctrl K"}`;
  field.setAttribute("role", "combobox");
  field.setAttribute("aria-controls", list.id);
  field.setAttribute("aria-expanded", "false");
  field.setAttribute("aria-autocomplete", "list");

  // The menu's pages (not its projects: the finder's own list has them all).
  const pages = [...document.querySelectorAll(".abl-nav a.abl-nav__link")]
    .filter((link) => !link.getAttribute("href").startsWith("#"))
    .map((link) => ({
      href: link.getAttribute("href"),
      label: link.lastElementChild.textContent.trim(),
      icon: link.querySelector(".abl-nav__icon"),
      hosts: [],
      labels: [],
    }));
  let projects = null;
  let found = [];
  let chosen = -1;

  function load() {
    if (projects) return;
    projects = [];
    fetch("/projects/finder.json", { credentials: "same-origin" })
      .then((response) => (response.ok ? response.json() : []))
      .then((data) => {
        projects = data;
        if (document.activeElement === field) show();
      })
      .catch(() => {}); // the menu's pages and the search page still work
  }

  function rank(item, words) {
    const label = item.label.toLowerCase();
    const text = [label, ...item.hosts, ...item.labels].join(" ").toLowerCase();
    if (!words.every((word) => text.includes(word))) return -1;
    const where = label.startsWith(words[0])
      ? 0
      : words.every((w) => label.includes(w))
        ? 1
        : 2;
    return where + (item.archived ? 3 : 0);
  }

  function row(item, index) {
    const option = document.createElement("li");
    option.id = `finder-${index}`;
    option.setAttribute("role", "option");
    option.setAttribute("aria-selected", "false");
    const link = document.createElement("a");
    link.className = "abl-menu__item";
    link.href = item.href;
    link.tabIndex = -1;
    if (item.icon) {
      link.append(item.icon.cloneNode(true));
    } else {
      const icon = document.createElement("span");
      icon.className = "abl-nav__icon";
      if (item.image) {
        const img = document.createElement("img");
        img.src = item.image;
        img.alt = "";
        icon.append(img);
      } else {
        icon.classList.add("abl-nav__initial");
        icon.setAttribute("aria-hidden", "true");
        icon.textContent = item.label.slice(0, 1);
      }
      link.append(icon);
    }
    const label = document.createElement("span");
    label.textContent = item.label;
    link.append(label);
    for (const name of item.labels) {
      const badge = document.createElement("span");
      badge.className = "abl-badge abl-tone-info";
      badge.textContent = name;
      link.append(badge);
    }
    const host = item.hosts.find((h) => h !== item.label);
    const note = item.archived ? "archived" : host;
    if (note) {
      const muted = document.createElement("span");
      muted.className = "abl-muted";
      muted.textContent = note;
      link.append(muted);
    }
    option.append(link);
    return option;
  }

  function show() {
    const words = field.value.trim().toLowerCase().split(/\s+/).filter(Boolean);
    if (!words.length) return close();
    const known = new Set((projects || []).map((p) => p.href));
    const items = [
      ...pages.filter((p) => !known.has(p.href)),
      ...(projects || []),
    ];
    found = items
      .map((item) => [rank(item, words), item])
      .filter(([score]) => score >= 0)
      .sort((a, b) => a[0] - b[0])
      .slice(0, most)
      .map(([, item]) => item);
    list.replaceChildren(...found.map(row));
    list.hidden = !found.length;
    field.setAttribute("aria-expanded", String(!list.hidden));
    choose(found.length ? 0 : -1);
  }

  function choose(index) {
    chosen = index;
    [...list.children].forEach((option, i) =>
      option.setAttribute("aria-selected", String(i === index)),
    );
    if (index < 0) {
      field.removeAttribute("aria-activedescendant");
    } else {
      field.setAttribute("aria-activedescendant", `finder-${index}`);
      list.children[index].scrollIntoView({ block: "nearest" });
    }
  }

  function close() {
    list.hidden = true;
    field.setAttribute("aria-expanded", "false");
    choose(-1);
  }

  field.addEventListener("focus", load);
  field.addEventListener("input", show);
  field.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !list.hidden) {
      event.preventDefault();
      close();
    } else if (
      (event.key === "ArrowDown" || event.key === "ArrowUp") &&
      found.length
    ) {
      event.preventDefault();
      if (list.hidden) return show();
      const step = event.key === "ArrowDown" ? 1 : -1;
      choose((chosen + step + found.length) % found.length);
    } else if (event.key === "Enter" && !list.hidden && chosen >= 0) {
      event.preventDefault();
      location.href = found[chosen].href;
    }
  });
  // Keep the focus in the field when the list is clicked, so that the
  // click reaches the link before the list closes.
  list.addEventListener("mousedown", (event) => event.preventDefault());
  field.addEventListener("blur", close);
})();

// The report's chart (`data-aa-chart`, from `ui.chart`): a line on the point
// under the pointer, with its figures. A drag across the chart opens the
// days it spans, a click the day (or month) under it. Focused, it is a
// slider: the arrow keys move along the points, Enter opens the one shown.
document.querySelectorAll("[data-aa-chart]").forEach((plot) => {
  const { unit, what, compared, top, points } = JSON.parse(plot.dataset.aaChart);
  const last = points.length - 1;
  const opens = unit !== "hour"; // a custom range is whole days
  const part = (name) => {
    const element = document.createElement("div");
    element.className = name;
    element.hidden = true;
    plot.append(element);
    return element;
  };
  const span = part("aa-chart__span");
  const cursor = part("aa-chart__cursor");
  const dot = part("aa-chart__dot abl-toned abl-tone-info"); // the line's colour
  const tip = part("aa-chart__tip");
  tip.setAttribute("aria-hidden", "true");
  plot.tabIndex = 0;
  plot.setAttribute("role", "slider");
  plot.setAttribute("aria-label", `${what} per ${unit}`);
  plot.setAttribute("aria-valuemin", "0");
  plot.setAttribute("aria-valuemax", String(last));
  let shown = -1;
  let from = -1;

  const x = (i) => (last ? (i * 100) / last : 0);
  const count = (n) => n.toLocaleString("en-US");
  const at = (event) => {
    const box = plot.getBoundingClientRect();
    const i = Math.round(((event.clientX - box.left) / box.width) * last);
    return Math.max(0, Math.min(last, i));
  };

  function show(i) {
    shown = i;
    const [name, , , value, before, usual] = points[i];
    const lines = [name, `${count(value)} ${what}`];
    if (usual) {
      const [low, high] = usual;
      lines.push(`Usually ${low === high ? count(low) : `${count(low)}–${count(high)}`}`);
    }
    if (compared && before !== null) {
      const change = before
        ? ` (${value >= before ? "+" : "−"}${Math.abs(Math.round(((value - before) / before) * 100))}%)`
        : "";
      lines.push(`${count(before)} ${compared}${change}`);
    }
    tip.replaceChildren(
      ...lines.map((text) => {
        const line = document.createElement("span");
        line.textContent = text;
        return line;
      }),
    );
    for (const element of [cursor, dot, tip]) {
      element.style.setProperty("--x", `${x(i)}%`);
      element.hidden = false;
    }
    dot.style.setProperty("--y", `${100 - (value / top) * 100}%`);
    tip.style.setProperty("--shift", x(i) > 60 ? "calc(-100% - .75rem)" : ".75rem");
    plot.setAttribute("aria-valuenow", String(i));
    plot.setAttribute("aria-valuetext", lines.join(", "));
  }

  function hide() {
    shown = -1;
    for (const element of [cursor, dot, tip, span]) element.hidden = true;
  }

  function open(a, b) {
    const url = new URL(location.href);
    url.searchParams.set("range", "custom");
    url.searchParams.set("start", points[Math.min(a, b)][1]);
    url.searchParams.set("end", points[Math.max(a, b)][2]);
    location.href = url.href;
  }

  plot.addEventListener("pointerdown", (event) => {
    if (event.button !== 0) return;
    from = at(event);
    plot.setPointerCapture(event.pointerId);
  });
  plot.addEventListener("pointermove", (event) => {
    const i = at(event);
    show(i);
    span.hidden = from < 0 || i === from;
    if (span.hidden) return;
    span.style.setProperty("--from", `${x(Math.min(from, i))}%`);
    span.style.setProperty("--width", `${Math.abs(x(i) - x(from))}%`);
  });
  plot.addEventListener("pointerup", (event) => {
    if (from < 0) return;
    const [a, b] = [from, at(event)];
    from = -1;
    span.hidden = true;
    // A tap on a phone shows the point; it doesn't leave the page.
    if (a !== b || (opens && event.pointerType !== "touch")) open(a, b);
  });
  plot.addEventListener("pointercancel", () => {
    from = -1;
    hide();
  });
  plot.addEventListener("pointerleave", () => {
    if (from < 0) hide();
  });

  plot.addEventListener("focus", () => {
    if (shown < 0) show(last);
  });
  plot.addEventListener("blur", hide);
  plot.addEventListener("keydown", (event) => {
    const moves = { ArrowLeft: -1, ArrowRight: 1, Home: -last, End: last };
    if (event.key in moves) {
      event.preventDefault();
      show(Math.max(0, Math.min(last, (shown < 0 ? last : shown) + moves[event.key])));
    } else if (event.key === "Enter" && opens && shown >= 0) {
      open(shown, shown);
    } else if (event.key === "Escape") {
      hide();
    }
  });
});
