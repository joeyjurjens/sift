// Pages link to each other by file (`../guides/facets.md#ranges`), so links
// work when the Markdown is read on GitHub. This turns them into the site's
// URLs (`/guides/facets/#ranges`) and fails the build on links to pages
// that don't exist.
import { existsSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { visit } from "unist-util-visit";

const contentRoot = path.join(
  path.dirname(fileURLToPath(import.meta.url)),
  "src/content/docs",
);

function siteUrl(base, target) {
  const slug = path
    .relative(contentRoot, target)
    .replace(/\.mdx?$/, "")
    .replace(/(^|\/)index$/, "")
    .split(path.sep)
    .join("/");
  return `${base}${slug ? `${slug}/` : ""}`;
}

export default function remarkMdLinks({ base = "/" } = {}) {
  return (tree, file) => {
    const source = file.path ?? file.history?.[0];
    if (!source || !source.startsWith(contentRoot)) return;
    visit(tree, ["link", "definition"], (node) => {
      const url = node.url;
      if (!url || /^[a-z]+:/i.test(url) || url.startsWith("/") || url.startsWith("#")) {
        return;
      }
      const [pathname, hash] = url.split("#");
      if (!/\.mdx?$/.test(pathname)) return;
      const target = path.resolve(path.dirname(source), pathname);
      if (!existsSync(target)) {
        throw new Error(`${path.relative(contentRoot, source)}: broken link to ${url}`);
      }
      node.url = siteUrl(base, target) + (hash ? `#${hash}` : "");
    });
  };
}
