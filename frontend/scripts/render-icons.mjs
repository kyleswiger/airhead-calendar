// Render the PNG app icons in public/ from their SVG sources.
//
//   cd frontend && node scripts/render-icons.mjs
//
// Uses the Playwright Chromium that @playwright/test (a devDependency) already
// downloads: each SVG is drawn at the exact target pixel size (deviceScaleFactor 1)
// and screenshotted, so the output is reproducible and adds no dependency.
//
// CACHING: the deploy uploads every file except index.html with
// `Cache-Control: public,max-age=31536000,immutable`, and files in public/ are not
// content-hashed. Browsers and CloudFront will keep an old icon or manifest for a
// year. So every reference to these files (the <link> tags in index.html and the
// icon `src` values in public/manifest.json) carries a `?v=N` query string. After
// changing an icon or the manifest, bump N in BOTH places; re-rendering alone ships
// nothing to devices that already have the old file.

import { chromium } from "@playwright/test";
import { readFile } from "node:fs/promises";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const publicDir = join(dirname(fileURLToPath(import.meta.url)), "..", "public");
const BG = "#12141a";

// opaque: paint the page background behind the SVG so no pixel is transparent
// (iOS apple-touch-icon must be opaque; it applies its own corner mask).
const targets = [
  { src: "icon.svg", out: "icon-192.png", size: 192, opaque: false },
  { src: "icon.svg", out: "icon-512.png", size: 512, opaque: false },
  { src: "icon-maskable.svg", out: "icon-maskable-512.png", size: 512, opaque: true },
  { src: "icon.svg", out: "apple-touch-icon.png", size: 180, opaque: true },
];

const browser = await chromium.launch();
try {
  for (const t of targets) {
    const svg = await readFile(join(publicDir, t.src), "utf8");
    const dataUrl = `data:image/svg+xml;base64,${Buffer.from(svg).toString("base64")}`;
    const page = await browser.newPage({
      viewport: { width: t.size, height: t.size },
      deviceScaleFactor: 1,
    });
    await page.setContent(
      `<!doctype html><html><body style="margin:0;background:${t.opaque ? BG : "transparent"}">` +
        `<img src="${dataUrl}" width="${t.size}" height="${t.size}" style="display:block"></body></html>`,
    );
    await page.locator("img").evaluate((img) => img.decode());
    await page.screenshot({
      path: join(publicDir, t.out),
      clip: { x: 0, y: 0, width: t.size, height: t.size },
      omitBackground: !t.opaque,
    });
    await page.close();
    process.stdout.write(`${t.out} ${t.size}x${t.size}${t.opaque ? " opaque" : ""}\n`);
  }
} finally {
  await browser.close();
}
