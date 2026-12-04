// Passerby tracker: privacy-friendly, self-hosted web analytics.
//
// Served minified at /t.js; this, its source, is at /static/t.js, so you
// can check everything it does: for each page view it sends the page URL,
// the referrer, the page load time, whether the browser is automated, the
// screen's width as a class (phone, tablet, laptop or desktop: never the
// width itself) and the browser's language (its first part: "fr", not
// "fr-CA"). Then a heartbeat every 15 seconds while the page is visible,
// and one when it is hidden (to measure time on page), with how far down
// the page was scrolled and the Core Web Vitals measured so far (LCP, INP
// and CLS: how fast the page showed, answered and settled).
//
// Not-found pages: add data-404 to their <html> or <body>, or call
// window.abilianAnalytics.notFound(), and they are counted as such.
// It sets no cookies. It stores one thing, and only if the visitor asks:
// their objection, in the site's local storage (see opting out below).
//
// Usage: <script defer src="https://<server>/t.js"></script>
// Add data-auto-track="false" to send page views yourself with
// window.abilianAnalytics.pageview(), e.g. from a router hook.
//
// Custom events, for example sign-ups:
//   window.abilianAnalytics.track("Signup", {plan: "pro"}),
// or, with no code, attributes on what people click:
//   <button data-event="Signup" data-event-plan="pro">
// Properties are a few short strings (10 at most): never put anything
// personal in them (an email, a name, an account number).
//
// Clicks on links to other sites and on files (PDF, archives, office
// documents, media) are counted without markup, as "Outbound link" and
// "File download" events, with the address, less its query string, as their
// `url`. Add data-outbound="off" to the script tag to count neither.
//
// Forms sent are counted as "Form submission" events, with the form's id,
// its name or the path it is sent to as their `form`: never what was typed
// in it. Add data-forms="off" to the script tag not to count them.
//
// Addresses with something personal in their path (/orders/8812): add
// data-before-send="fixUrl" to the script tag, fixUrl being a function of
// the page that gets each address before it is sent and returns it, changed
// or not ("/orders/:id"), or nothing for the hit not to be sent at all.
//
// Opting out: put <div data-aa-optout></div> on the privacy page. The
// tracker fills it with a checkbox; unticking it stores the visitor's
// objection, and this browser then sends nothing to the server. A site's
// own consent interface can call window.abilianAnalytics.optOut(),
// .optIn() and .isOptedOut() instead.
(function () {
  "use strict";

  var script = document.currentScript;
  if (!script) return;

  var ENDPOINT = new URL(script.src).origin + "/t";
  var HEARTBEAT_MS = 15000;
  var OUTBOUND = script.getAttribute("data-outbound") !== "off";
  var FORMS = script.getAttribute("data-forms") !== "off";
  var FILE = /\.(pdf|zip|docx?|xlsx?|pptx?|od[tsp]|csv|mp3|mp4|dmg|exe)$/i;
  var MAX_PROPERTY = 128; // the server keeps no more of a property
  var OPT_OUT = "abilian-analytics:opt-out"; // the local storage key
  var BEFORE_SEND = script.getAttribute("data-before-send"); // a function's name
  var TEXTS = {
    en: {
      label: "My visits are counted in this site's audience measurement (visit statistics, no cookie).",
      counted: "Untick to stop: your choice is kept in this browser.",
      stopped: "This browser's visits are not counted any more.",
      unavailable: "This browser doesn't let the site keep your choice. To object, turn on Global Privacy Control in its settings.",
    },
    fr: {
      label: "Mes visites sont comptées dans la mesure d'audience de ce site (statistiques de fréquentation, sans cookie).",
      counted: "Décochez pour arrêter\u00a0: votre choix est conservé dans ce navigateur.",
      stopped: "Les visites de ce navigateur ne sont plus comptées.",
      unavailable: "Ce navigateur ne permet pas au site de conserver votre choix. Pour vous opposer, activez Global Privacy Control dans ses réglages.",
    },
  };

  var eventId = null;
  var lastPage = null;
  var firstPage = null; // the page the browser loaded
  var isFirstPage = true;
  var notFound = false; // the page view said so (notFound())

  // How the page view went, sent with each heartbeat: the deepest scroll,
  // as a percentage, and the Core Web Vitals. LCP is measured on the page
  // the browser loaded only: a single-page app's next views have none.
  var measures;
  function resetMeasures() {
    measures = { scroll: 0, lcp: null, inp: null, cls: 0 };
    shifts = { value: 0, first: 0, last: 0 };
  }
  var shifts;
  resetMeasures();

  function onScroll() {
    var height = document.documentElement.scrollHeight;
    if (!height) return;
    var seen = Math.round(((window.scrollY + window.innerHeight) / height) * 100);
    measures.scroll = Math.max(measures.scroll, Math.min(seen, 100));
  }

  function observe(type, options, callback) {
    try {
      new PerformanceObserver(function (list) {
        list.getEntries().forEach(callback);
      }).observe(Object.assign({ type: type, buffered: true }, options));
    } catch (e) {} // a browser without this kind of entry measures nothing
  }
  observe("largest-contentful-paint", {}, function (entry) {
    // Before the first page view is sent, or on it: the loaded page's.
    if (!lastPage || lastPage === firstPage) {
      measures.lcp = Math.round(entry.startTime);
    }
  });
  // INP: the slowest interaction, as web-vitals counts it on pages with
  // fewer than 50 of them.
  observe("event", { durationThreshold: 40 }, function (entry) {
    if (entry.interactionId) {
      measures.inp = Math.max(measures.inp || 0, Math.round(entry.duration));
    }
  });
  // CLS: the largest burst of layout shifts (each within 1 s of the one
  // before, 5 s at most), shifts that follow an input left out.
  observe("layout-shift", {}, function (entry) {
    if (entry.hadRecentInput) return;
    var t = entry.startTime;
    if (shifts.value && t - shifts.last < 1000 && t - shifts.first < 5000) {
      shifts.value += entry.value;
    } else {
      shifts.value = entry.value;
      shifts.first = t;
    }
    shifts.last = t;
    measures.cls = Math.max(measures.cls, Math.round(shifts.value * 1000) / 1000);
  });

  function newId() {
    return Math.random().toString(36).slice(2) + Date.now().toString(36);
  }

  function loadTime() {
    var entries = performance.getEntriesByType
      ? performance.getEntriesByType("navigation")
      : [];
    return entries.length ? Math.round(entries[0].domContentLoadedEventEnd) : null;
  }

  function screenClass() {
    var width = window.screen.width;
    if (width < 576) return "phone";
    if (width < 992) return "tablet";
    if (width < 1440) return "laptop";
    return "desktop";
  }

  function marked404() {
    return (
      notFound ||
      document.documentElement.hasAttribute("data-404") ||
      (!!document.body && document.body.hasAttribute("data-404"))
    );
  }

  // A page view, or with `heartbeat`, how the page view `eventId` goes on.
  function send(referrer, withLoadTime, heartbeat) {
    post({
      url: location.href,
      referrer: referrer,
      loadTime: withLoadTime ? loadTime() : null,
      webdriver: !!navigator.webdriver,
      eventId: eventId,
      heartbeat: heartbeat,
      // The page shows the opt-out switch: the project's settings say so.
      optOutShown: !!document.querySelector("[data-aa-optout]"),
      screen: screenClass(),
      language: navigator.language || "",
      notFound: marked404(),
      scroll: measures.scroll,
      lcp: measures.lcp,
      inp: measures.inp,
      cls: measures.cls,
    });
  }

  // Whether the visitor objected; null when the browser refuses storage
  // (some private modes), which then can't keep an objection.
  function optedOut() {
    try {
      return localStorage.getItem(OPT_OUT) !== null;
    } catch (e) {
      return null;
    }
  }

  // Store or remove the objection; false when the browser refuses.
  function setOptedOut(objects) {
    try {
      if (objects) localStorage.setItem(OPT_OUT, "1");
      else localStorage.removeItem(OPT_OUT);
      return true;
    } catch (e) {
      return false;
    }
  }

  // Every request goes through here: checked each time, so opting out
  // stops even the heartbeats of the page already open.
  function post(body) {
    if (optedOut()) return;
    if (BEFORE_SEND) {
      body.url = window[BEFORE_SEND](body.url);
      if (!body.url) return;
    }
    fetch(ENDPOINT, {
      method: "POST",
      // text/plain keeps this a "simple" request: no CORS preflight.
      headers: { "Content-Type": "text/plain" },
      body: JSON.stringify(body),
      credentials: "omit",
      keepalive: true,
    }).catch(function () {});
  }

  function pageview() {
    // Ignore changes to the #fragment only.
    var page = location.origin + location.pathname + location.search;
    if (page === lastPage) return;
    var referrer = lastPage || document.referrer;
    if (eventId) send("", false, true); // the last word on the page left
    if (lastPage) resetMeasures();
    lastPage = page;
    if (isFirstPage) firstPage = page;
    notFound = false;
    eventId = newId();
    onScroll();
    send(referrer, isFirstPage);
    isFirstPage = false;
  }

  function track(name, props) {
    if (typeof name !== "string" || !name) return;
    post({
      url: location.href,
      webdriver: !!navigator.webdriver,
      eventId: newId(),
      event: name,
      props: props || {},
    });
  }

  // What a click on a link counts, if anything: a link to another site, or
  // to a file of this one.
  function linkEvent(link) {
    var url;
    try {
      url = new URL(link.href);
    } catch (e) {
      return null;
    }
    if (url.protocol !== "http:" && url.protocol !== "https:") return null;
    var address = (url.origin + url.pathname).slice(0, MAX_PROPERTY);
    if (url.hostname !== location.hostname) return ["Outbound link", address];
    if (FILE.test(url.pathname)) return ["File download", address];
    return null;
  }

  // Clicks on elements carrying data-event, whose data-event-<key>
  // attributes are its properties; else on links to other sites or to
  // files. Middle clicks open links too. In the capture phase, before a
  // link navigates (keepalive lets the request outlive the page).
  function onClick(event) {
    if (event.type === "auxclick" && event.button !== 1) return;
    if (!event.target.closest) return;
    var element = event.target.closest("[data-event]");
    if (element) {
      var props = {};
      for (var i = 0; i < element.attributes.length; i++) {
        var attribute = element.attributes[i];
        if (attribute.name.indexOf("data-event-") === 0) {
          props[attribute.name.slice("data-event-".length)] = attribute.value;
        }
      }
      track(element.getAttribute("data-event"), props);
      return;
    }
    var link = OUTBOUND && event.target.closest("a[href]");
    var counted = link && linkEvent(link);
    if (counted) track(counted[0], { url: counted[1] });
  }
  document.addEventListener("click", onClick, true);
  document.addEventListener("auxclick", onClick, true);

  // A form sent, once the browser has checked its fields: which form, never
  // its fields. getAttribute: a field named "id" or "action" would shadow
  // the form's own properties.
  function onSubmit(event) {
    var form = event.target;
    if (!(form instanceof HTMLFormElement)) return;
    var name = form.getAttribute("id") || form.getAttribute("name");
    if (!name) {
      try {
        name = new URL(form.getAttribute("action") || "", location.href).pathname;
      } catch (e) {
        name = "";
      }
    }
    track("Form submission", { form: name.slice(0, MAX_PROPERTY) });
  }
  if (FORMS) document.addEventListener("submit", onSubmit, true);

  function heartbeat() {
    if (document.visibilityState === "visible" && eventId) send("", false, true);
  }
  // Hidden: the tab changed or closed, perhaps for good. The last heartbeat
  // carries what was measured until then.
  document.addEventListener("visibilitychange", function () {
    if (document.visibilityState === "hidden" && eventId) send("", false, true);
  });
  window.addEventListener("scroll", onScroll, { passive: true });

  if (script.getAttribute("data-auto-track") !== "false") {
    ["pushState", "replaceState"].forEach(function (name) {
      var original = history[name];
      history[name] = function () {
        var result = original.apply(this, arguments);
        pageview();
        return result;
      };
    });
    window.addEventListener("popstate", pageview);
    if (loadTime() === 0) {
      // With `defer`, this runs before DOMContentLoaded ends, when the
      // page's load time is still 0: count the page view just after.
      document.addEventListener("DOMContentLoaded", function () {
        setTimeout(pageview, 0);
      });
    } else {
      pageview();
    }
  }

  // The opt-out switch, in the page's language unless its data-aa-optout-*
  // attributes give the texts. What the element held shows without
  // JavaScript.
  function optOutSwitch(element) {
    var lang = /^fr\b/i.test(document.documentElement.lang) ? "fr" : "en";
    function text(key) {
      return element.getAttribute("data-aa-optout-" + key) || TEXTS[lang][key];
    }
    var label = document.createElement("label");
    var box = document.createElement("input");
    var status = document.createElement("p");
    box.type = "checkbox";
    label.append(box, " ", text("label"));
    status.className = "aa-optout__status";
    status.setAttribute("aria-live", "polite");
    element.classList.add("aa-optout");
    element.replaceChildren(label, status);

    // objects: as optedOut() returns it.
    function show(objects) {
      box.checked = !objects;
      box.disabled = objects === null;
      status.textContent = text(
        objects === null ? "unavailable" : objects ? "stopped" : "counted"
      );
    }
    box.addEventListener("change", function () {
      show(setOptedOut(!box.checked) ? optedOut() : null);
    });
    show(optedOut());
  }

  function fillSwitches() {
    document.querySelectorAll("[data-aa-optout]").forEach(optOutSwitch);
  }
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", fillSwitches);
  } else {
    fillSwitches();
  }

  setInterval(heartbeat, HEARTBEAT_MS);
  window.abilianAnalytics = {
    pageview: pageview,
    track: track,
    notFound: function () {
      notFound = true;
      if (eventId) send("", false, true);
    },
    optOut: function () {
      return setOptedOut(true);
    },
    optIn: function () {
      return setOptedOut(false);
    },
    isOptedOut: function () {
      return optedOut() === true;
    },
  };
})();
