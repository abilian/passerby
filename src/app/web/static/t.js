// Abilian Analytics tracker: privacy-friendly, self-hosted web analytics.
//
// Deliberately not minified, so you can check everything it does:
// for each page view it sends the page URL, the referrer, the page load
// time and whether the browser is automated, then a heartbeat every 15
// seconds while the page is visible (to measure time on page).
// It sets no cookies and uses no local or session storage.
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
(function () {
  "use strict";

  var script = document.currentScript;
  if (!script) return;

  var ENDPOINT = new URL(script.src).origin + "/t";
  var HEARTBEAT_MS = 15000;
  var OUTBOUND = script.getAttribute("data-outbound") !== "off";
  var FILE = /\.(pdf|zip|docx?|xlsx?|pptx?|od[tsp]|csv|mp3|mp4|dmg|exe)$/i;
  var MAX_PROPERTY = 128; // the server keeps no more of a property

  var eventId = null;
  var lastPage = null;
  var isFirstPage = true;

  function newId() {
    return Math.random().toString(36).slice(2) + Date.now().toString(36);
  }

  function loadTime() {
    var entries = performance.getEntriesByType
      ? performance.getEntriesByType("navigation")
      : [];
    return entries.length ? Math.round(entries[0].domContentLoadedEventEnd) : null;
  }

  function send(referrer, withLoadTime) {
    post({
      url: location.href,
      referrer: referrer,
      loadTime: withLoadTime ? loadTime() : null,
      webdriver: !!navigator.webdriver,
      eventId: eventId,
    });
  }

  function post(body) {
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
    lastPage = page;
    eventId = newId();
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

  function heartbeat() {
    if (document.visibilityState === "visible" && eventId) send("", false);
  }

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

  setInterval(heartbeat, HEARTBEAT_MS);
  window.abilianAnalytics = { pageview: pageview, track: track };
})();
