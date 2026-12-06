// The search console's shared behaviour, on plain server-rendered pages.
//
// - In-place navigation: links and forms inside the app load their result
//   with fetch and swap the app in, so moving around feels instant and
//   keeps the page's state; history, titles and breadcrumbs follow. Anything
//   unexpected falls back to a normal page load, and everything works
//   without JavaScript.
// - Components: scripts register `sift.start(selector, init)`; each element
//   matching it is started once, on load and after every swap.
// - Forms marked data-sift-dirty say when they have unsaved changes and ask
//   before leaving with them; buttons with data-confirm ask before acting.
(() => {
  "use strict";

  const starters = [];
  const sift = (window.sift = {
    start(selector, init) {
      starters.push([selector, init]);
      if (document.readyState !== "loading") startIn(document);
    },
  });

  function startIn(root) {
    for (const [selector, init] of starters) {
      for (const element of root.querySelectorAll(selector)) {
        if (element.siftStarted?.has(init)) continue;
        (element.siftStarted ??= new Set()).add(init);
        try {
          init(element);
        } catch (error) {
          console.error("sift: a component failed to start", selector, error);
        }
      }
    }
  }

  // Unsaved changes.
  sift.start("form[data-sift-dirty]", (form) => {
    const bar = form.querySelector("[data-sift-savebar]");
    const status = bar?.querySelector(".sift-savebar-status");
    const mark = () => {
      if (form.dataset.dirtyNow === "true") return;
      form.dataset.dirtyNow = "true";
      if (bar) bar.dataset.dirty = "true";
      if (status) status.textContent = status.dataset.dirty;
    };
    form.addEventListener("input", mark);
    form.addEventListener("change", mark);
  });
  const dirtyForm = () => document.querySelector("form[data-dirty-now='true']");
  let submitting = false;
  window.addEventListener("beforeunload", (event) => {
    if (dirtyForm() && !submitting) event.preventDefault();
  });

  // Toasts close themselves when they're good news; any can be dismissed.
  sift.start(".sift-toast", (toast) => {
    toast.querySelector(".sift-toast-close")?.addEventListener("click", () => toast.remove());
    if (toast.classList.contains("sift-toast-success")) setTimeout(() => toast.remove(), 6000);
  });

  // Menus (details) close when you click elsewhere or press Escape.
  document.addEventListener("click", (event) => {
    for (const menu of document.querySelectorAll("details[data-sift-menu][open]")) {
      if (!menu.contains(event.target)) menu.open = false;
    }
  });
  sift.start("details[data-sift-menu]", (menu) => {
    menu.addEventListener("keydown", (event) => {
      if (event.key === "Escape") {
        menu.open = false;
        menu.querySelector("summary")?.focus();
      }
    });
  });

  document.addEventListener("click", (event) => {
    const button = event.target.closest("[data-confirm]");
    if (button && !window.confirm(button.dataset.confirm)) {
      event.preventDefault();
      event.stopImmediatePropagation();
    }
  }, true);

  // In-place navigation.
  const app = () => document.querySelector("[data-sift-app]");
  const base = () => app()?.dataset.siftBase || "";
  const progress = document.createElement("div");
  progress.className = "sift-progress";
  progress.setAttribute("aria-hidden", "true");

  function inConsole(url) {
    return url.origin === location.origin && base() && url.pathname.startsWith(base());
  }

  function leaveDirty() {
    return !dirtyForm() || window.confirm("Leave without saving your changes?");
  }

  // Loads `url` into the app. Only when the request itself fails (offline,
  // blocked) does it answer false, so a form can be posted natively: once a
  // response came back the server has acted, and posting again repeats it.
  async function load(url, init = {}, { push = true, keepScroll = false } = {}) {
    document.body.append(progress);
    progress.classList.add("sift-progress-on");
    const posting = Boolean(init.method && init.method !== "GET");
    let response;
    try {
      response = await fetch(url, {
        ...init,
        credentials: "same-origin",
        headers: { "X-Sift-Navigation": "1", ...(init.headers || {}) },
      });
    } catch {
      progress.classList.remove("sift-progress-on");
      submitting = true;
      if (posting) return false;
      location.href = url;
      return true;
    }
    try {
      const type = response.headers.get("Content-Type") || "";
      const html = await response.text();
      const page = type.includes("text/html")
        ? new DOMParser().parseFromString(html, "text/html")
        : null;
      const incoming = page?.querySelector("[data-sift-app]");
      const finalUrl = new URL(response.url);
      if (!incoming || !inConsole(finalUrl)) {
        leaveFor(response, html, posting);
        return true;
      }
      swap(page, incoming);
      const target = finalUrl.href;
      if (push && target !== location.href) history.pushState({ sift: true }, "", target);
      else history.replaceState({ sift: true }, "", target);
      const error = app().querySelector(".errorlist, [role=alert]");
      if (error) error.scrollIntoView({ block: "center" });
      else if (!keepScroll) window.scrollTo({ top: 0 });
      focusHeading();
    } finally {
      progress.classList.remove("sift-progress-on");
    }
    return true;
  }

  // A response that isn't a console page: go where it is, as the browser
  // would have. A redirect's target, or a GET, is loaded by its URL; a
  // post's own answer (an error page, say) is shown as it came, unrepeated.
  function leaveFor(response, body, posting) {
    submitting = true;
    if (!posting || response.redirected) {
      location.href = response.url;
      return;
    }
    document.open();
    document.write(body);
    document.close();
  }

  function swap(page, incoming) {
    app().replaceWith(incoming);
    document.title = page.title;
    const crumbs = document.querySelector(".breadcrumbs");
    const newCrumbs = page.querySelector(".breadcrumbs");
    if (crumbs && newCrumbs) crumbs.replaceWith(newCrumbs);
    startIn(incoming);
  }

  function focusHeading() {
    const heading = app()?.querySelector(".sift-topbar h1, .sift-topbar h2");
    if (!heading) return;
    heading.setAttribute("tabindex", "-1");
    heading.focus({ preventScroll: true });
  }

  document.addEventListener("click", (event) => {
    if (event.defaultPrevented || event.button !== 0) return;
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    const link = event.target.closest("a[href]");
    if (!link || link.target || link.hasAttribute("download") || link.dataset.siftNative !== undefined) return;
    if (!app()?.contains(link) && !link.closest(".breadcrumbs")) return;
    const url = new URL(link.href, location.href);
    if (!inConsole(url) || (url.hash && url.pathname === location.pathname)) return;
    event.preventDefault();
    if (leaveDirty()) load(url.href);
  });

  document.addEventListener("submit", async (event) => {
    const form = event.target;
    if (event.defaultPrevented || !app()?.contains(form) || form.dataset.siftNative !== undefined) return;
    const action = new URL(form.getAttribute("action") || location.href, location.href);
    if (!inConsole(action)) return;
    event.preventDefault();
    const data = new FormData(form, event.submitter);
    const method = (form.getAttribute("method") || "get").toUpperCase();
    if (method === "GET") {
      action.search = new URLSearchParams(data).toString();
      load(action.href);
      return;
    }
    form.dataset.dirtyNow = "false";
    const done = await load(action.href, { method, body: data }, { keepScroll: true });
    if (!done) {
      // The post never reached the server: this time, the browser's own submit.
      form.dataset.siftNative = "";
      form.requestSubmit(event.submitter);
    }
  });

  window.addEventListener("popstate", () => {
    if (app() && inConsole(new URL(location.href))) load(location.href, {}, { push: false });
  });

  document.addEventListener("DOMContentLoaded", () => startIn(document));
  if (document.readyState !== "loading") startIn(document);
})();
