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

    // The search box drops down the chosen page's suggestions, as on the
    // site; picking one searches for it here.
    const box = form.querySelector("[data-sift-suggestions-url]");
    const page = form.querySelector("select[name=sift_form]");
    let suggestions = null;
    const suggest = (autocomplete) => {
      suggestions?.destroy();
      const url = page?.selectedOptions[0]?.dataset.siftSuggestionsUrl || box?.dataset.siftSuggestionsUrl;
      if (!box || !url) return;
      suggestions = autocomplete(box, {
        mode: "html",
        url,
        onSelect: ({ value }, { input }) => {
          input.value = value;
          soon(0);
        },
      });
    };

    import(siftModule).then(({ facetSearch, autocomplete }) => {
      suggest(autocomplete);
      page?.addEventListener("change", () => suggest(autocomplete));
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
