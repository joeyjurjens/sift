// Search preview: results follow the search box and filters as they
// change, without reloading the page or losing the cursor. Each change
// fetches the page for the new search and swaps in its results, filters
// and pin/hide form; only the latest answer is shown.
(() => {
  "use strict";

  window.sift.start("form[data-sift-preview]", (form) => {
    let timer = null;
    let ticket = 0;

    const url = () => {
      const target = new URL(form.getAttribute("action") || location.href, location.href);
      const params = new URLSearchParams();
      for (const [key, value] of new FormData(form)) {
        if (value !== "") params.append(key, value);
      }
      target.search = params.toString();
      return target;
    };

    async function refresh() {
      const mine = ++ticket;
      const target = url();
      const results = form.querySelector("[data-sift-region=results]");
      results?.setAttribute("aria-busy", "true");
      try {
        const response = await fetch(target, { credentials: "same-origin" });
        const page = new DOMParser().parseFromString(await response.text(), "text/html");
        if (mine !== ticket) return;
        for (const name of ["results", "facets", "curate"]) {
          const current = document.querySelector(`[data-sift-region=${name}]`);
          const incoming = page.querySelector(`[data-sift-region=${name}]`);
          if (current && incoming) current.replaceWith(incoming);
        }
        history.replaceState(history.state, "", target);
      } catch {
        location.href = target; // something odd: the plain page is right too
      }
    }

    const soon = (delay) => {
      clearTimeout(timer);
      timer = setTimeout(refresh, delay);
    };

    form.addEventListener("input", (event) => {
      if (event.target.matches("input[type=search], input[type=text], input[type=number], input[type=date]")) soon(250);
    });
    form.addEventListener("change", (event) => {
      if (!event.target.matches("input[type=search], input[type=text]")) soon(0);
    });
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      soon(0);
    });
  });
})();
