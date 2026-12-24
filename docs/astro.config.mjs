import starlight from "@astrojs/starlight";
import { defineConfig } from "astro/config";
import starlightLlmsTxt from "starlight-llms-txt";

import remarkMdLinks from "./remark-md-links.mjs";

// Served by GitHub Pages under the repository's name.
const base = "/sift/";

export default defineConfig({
  site: "https://joeyjurjens.github.io",
  base,
  markdown: {
    remarkPlugins: [[remarkMdLinks, { base }]],
  },
  integrations: [
    starlight({
      title: "sift",
      description:
        "A search library for Python with one API for Elasticsearch, OpenSearch, Meilisearch, Typesense, Solr, PostgreSQL and SQLite.",
      social: [
        {
          icon: "github",
          label: "GitHub",
          href: "https://github.com/joeyjurjens/sift",
        },
      ],
      editLink: {
        baseUrl: "https://github.com/joeyjurjens/sift/edit/master/docs/",
      },
      plugins: [
        starlightLlmsTxt({
          projectName: "sift",
          description:
            "sift is a search library for Python. You define an index as a class and search it with the same API on Elasticsearch, OpenSearch, Meilisearch, Typesense, Solr, PostgreSQL, SQLite or in memory. django-sift adds Django integration, and django-sift-wagtail runs Wagtail's search on sift.",
          details:
            "The core package is python-sift (`import python_sift as sift`) and has no Django dependency. Django projects use django-sift (`import django_sift as sift`), which re-exports the core. Pages under guides/ and start/ are framework-neutral; pages under django/ and wagtail/ cover the integrations.",
          customSets: [
            {
              label: "Core library",
              description: "python-sift: indexes, searching, relevance, production and extending, without Django",
              paths: ["index", "start/**", "guides/**", "extending/**"],
            },
            {
              label: "Django",
              description: "django-sift: model indexes, automatic updates, search pages, sift.js, DRF, the search console and analytics",
              paths: ["django/**", "reference/django/**"],
            },
            {
              label: "Wagtail and django-modelsearch",
              description: "django-sift-wagtail and django-sift-modelsearch",
              paths: ["wagtail/**"],
            },
            {
              label: "Reference",
              description: "APIs, field types, configuration, backends, exceptions and Django settings",
              paths: ["reference/**", "troubleshooting"],
            },
          ],
          promote: ["index*", "start/**"],
          demote: ["contributing"],
          exclude: ["contributing"],
        }),
      ],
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
            "guides/writing-documents",
          ],
        },
        {
          label: "Searching",
          items: [
            "guides/searching",
            "guides/facets",
            "guides/autocomplete",
            "guides/relevance",
            "guides/conditional-ranking",
            "guides/distance-ranking",
            "guides/vectors",
            "guides/languages",
            "guides/multiple-indexes",
            "guides/result-groups",
            "guides/customer-data",
            "guides/caching",
            "guides/apis",
          ],
        },
        {
          label: "Production",
          items: [
            "guides/security",
            "guides/testing",
            "guides/testing-relevance",
            "guides/explaining-searches",
            "guides/engine-features",
            "guides/deploying",
          ],
        },
        {
          label: "Django",
          items: [
            "django/quick-start",
            "django/model-indexes",
            "django/automatic-updates",
            "django/search-pages",
            "django/sift-js",
            "django/search-suggestions",
            "django/drf-and-django-filter",
            "django/search-console",
            "django/searching-codes",
            "django/analytics",
            "django/translations",
            "django/security",
            "django/testing",
          ],
        },
        {
          label: "Wagtail and modelsearch",
          items: ["wagtail/setup", "wagtail/sift-api", "wagtail/taking-over"],
        },
        {
          label: "Extending",
          items: ["extending/writing-a-backend", "extending/conformance-suite"],
        },
        {
          label: "Reference",
          items: [
            "reference/search-api",
            "reference/search-params",
            "reference/indexes",
            "reference/field-types",
            "reference/configuration",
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
            {
              label: "Django",
              items: [
                "reference/django/settings",
                "reference/django/forms-and-views",
                "reference/django/sift-js",
                "reference/django/management-commands",
                "reference/django/system-checks",
              ],
            },
          ],
        },
        { label: "Troubleshooting", slug: "troubleshooting" },
        { label: "Contributing", slug: "contributing" },
        {
          label: "Changelog",
          link: "https://github.com/joeyjurjens/sift/blob/master/CHANGELOG.md",
        },
      ],
    }),
  ],
});
