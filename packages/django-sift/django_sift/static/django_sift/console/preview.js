// Search preview: results follow the search box and filters as they
// change, without reloading the page or losing the cursor. Each change
// fetches the page for the new search and swaps in its results, filters
// and pin/hide form; only the latest answer is shown.
(() => {
  "use strict";

  // The facet search boxes run as on search pages, from sift.js beside this file.
  const siftModule = new URL("../sift.js", document.currentScript.src);

  window.sift.start("form[data-sift-preview]", (form) => {
    let values = null;

    const url = (submitter = null) => {
      const target = new URL(form.getAttribute("action") || location.href, location.href);
      const params = new URLSearchParams();
      for (const [key, value] of new FormData(form, submitter)) {
        if (value !== "") params.append(key, value);
      }
      target.search = params.toString();
      return target;
    };

    // The page for the new search comes in whole; its regions replace ours.
    const swap = (html, response) => {
      const page = new DOMParser().parseFromString(html, "text/html");
      for (const name of ["results", "facets", "curate"]) {
        const current = document.querySelector(`[data-sift-region=${name}]`);
        const incoming = page.querySelector(`[data-sift-region=${name}]`);
        if (current && incoming) current.replaceWith(incoming);
      }
      values?.reveal();
      history.replaceState(history.state, "", response.url); // where a removed filter redirected
    };

    import(siftModule).then(({ facetSearch }) => {
      values = facetSearch(form, {
        url: form.getAttribute("action") || location.pathname,
        query: () => {
          const params = new URLSearchParams();
          for (const [key, value] of new FormData(form)) {
            if (value !== "") params.append(key, value);
          }
          return params;
        },
      });
    });

    const soon = (delay, submitter = null) => {
      const target = url(submitter);
      window.sift.fragment(form, target, null, {
        delay,
        swap,
        failed: () => {
          location.href = target; // something odd: the plain page is right too
        },
      });
    };

    form.addEventListener("input", (event) => {
      if (event.target.matches("[data-sift-facet-search]")) return;
      if (event.target.matches("input[type=search], input[type=text], input[type=number], input[type=date]")) soon(250);
    });
    form.addEventListener("change", (event) => {
      if (!event.target.matches("input[type=search], input[type=text]")) soon(0);
    });
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      soon(0, event.submitter);
    });
  });
})();
