import starlight from "@astrojs/starlight";
import { defineConfig } from "astro/config";

import remarkMdLinks from "./remark-md-links.mjs";

export default defineConfig({
  markdown: {
    remarkPlugins: [[remarkMdLinks, { base: "/" }]],
  },
  integrations: [
    starlight({
      title: "sift",
      description:
        "Search for Python and Django: one typed API on PostgreSQL, SQLite, Elasticsearch, OpenSearch, Meilisearch, Typesense and Solr.",
      social: [
        {
          icon: "github",
          label: "GitHub",
          href: "https://github.com/joeyjurjens/django-sift",
        },
      ],
      editLink: {
        baseUrl: "https://github.com/joeyjurjens/django-sift/edit/master/docs/",
      },
      sidebar: [
        {
          label: "Start here",
          items: [
            { label: "What is sift", slug: "" },
            "start/installation",
            "start/quick-start",
            "start/choosing-a-backend",
          ],
        },
        {
          label: "Indexes",
          items: [
            "guides/defining-an-index",
            "guides/fields",
            "guides/nested-fields",
            "guides/keeping-in-sync",
          ],
        },
        {
          label: "Searching",
          items: [
            "guides/searching",
            "guides/facets",
            "guides/autocomplete",
            "guides/relevance",
            "guides/vectors",
            "guides/languages",
            "guides/multiple-indexes",
            "guides/customer-data",
            "guides/caching",
          ],
        },
        {
          label: "Django",
          items: [
            "guides/search-pages",
            "guides/sift-js",
            "guides/apis",
            "guides/search-console",
            "guides/analytics",
            "guides/wagtail",
          ],
        },
        {
          label: "Running it",
          items: [
            "guides/security",
            "guides/testing",
            "guides/engine-features",
            "guides/writing-a-backend",
          ],
        },
        {
          label: "Reference",
          items: [
            "reference/settings",
            "reference/search-api",
            "reference/field-types",
            {
              label: "Backends",
              items: [
                "reference/backends",
                "reference/backends/postgres",
                "reference/backends/sqlite",
                "reference/backends/elasticsearch",
                "reference/backends/meilisearch",
                "reference/backends/typesense",
                "reference/backends/solr",
                "reference/backends/memory",
              ],
            },
            "reference/exceptions",
            "reference/management-commands",
            "reference/conformance-suite",
          ],
        },
        { label: "Contributing", slug: "contributing" },
      ],
    }),
  ],
});
