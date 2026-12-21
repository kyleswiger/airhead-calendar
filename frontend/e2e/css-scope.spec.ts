/**
 * CSS scope lint, no browser. Phone CSS ships in the same bundle as the
 * kiosk's, so a single unscoped selector in `src/phone/*.css` would restyle
 * the kitchen display. Every style rule there must start with `.phone` or
 * `html[data-surface="phone"]`, and every `@keyframes` name with `ph-`.
 */

import { readdirSync, readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { expect, test } from "@playwright/test";

const PHONE_DIR = fileURLToPath(new URL("../src/phone/", import.meta.url));

/** At-rules whose block holds ordinary style rules. */
const GROUPING = new Set(["media", "supports", "container", "layer", "scope", "starting-style"]);

interface Violation {
  line: number;
  text: string;
  reason: string;
}

/** Comma-split at the top level only: `:is(a, b)` and `[x=","]` stay whole. */
function splitSelectors(prelude: string): string[] {
  const out: string[] = [];
  let depth = 0;
  let quote: string | null = null;
  let current = "";
  for (const ch of prelude) {
    if (quote !== null) {
      if (ch === quote) quote = null;
    } else if (ch === '"' || ch === "'") {
      quote = ch;
    } else if (ch === "(" || ch === "[") {
      depth += 1;
    } else if (ch === ")" || ch === "]") {
      depth -= 1;
    } else if (ch === "," && depth === 0) {
      out.push(current);
      current = "";
      continue;
    }
    current += ch;
  }
  out.push(current);
  return out.map((s) => s.trim()).filter((s) => s.length > 0);
}

const SCOPED = /^(\.phone(?![\w-])|html\[data-surface=(["']?)phone\2\])/;

function isScoped(selector: string): boolean {
  return SCOPED.test(selector.replace(/\s+/g, " "));
}

/**
 * A tolerant brace walker: strips comments, honours strings, and treats the
 * text before each `{` as a prelude. Rules nested inside a style rule (CSS
 * nesting) inherit their parent's scope and are not re-checked.
 */
function lintCss(source: string): { rules: number; violations: Violation[] } {
  // Blank out comments, keeping newlines so line numbers stay right.
  const css = source.replace(/\/\*[\s\S]*?\*\//g, (c) => c.replace(/[^\n]/g, " "));
  type Frame = "top" | "group" | "style" | "opaque";
  const stack: Frame[] = ["top"];
  const violations: Violation[] = [];
  let rules = 0;
  let prelude = "";
  let preludeLine = 1;
  let line = 1;
  let quote: string | null = null;

  for (const ch of css) {
    if (ch === "\n") line += 1;
    if (quote !== null) {
      if (ch === quote) quote = null;
      prelude += ch;
      continue;
    }
    if (ch === '"' || ch === "'") {
      quote = ch;
      prelude += ch;
      continue;
    }
    if (ch === "{") {
      const text = prelude.trim();
      const parent = stack[stack.length - 1] ?? "top";
      let frame: Frame = "opaque";
      if (parent === "style") {
        frame = "style"; // nested rule or nested at-rule: inherits the parent's scope
      } else if (parent === "opaque") {
        frame = "opaque"; // keyframe selectors (0%, to), @font-face bodies...
      } else if (text.startsWith("@")) {
        const at = /^@([\w-]+)\s*(.*)$/s.exec(text);
        const name = (at?.[1] ?? "").toLowerCase();
        const rest = (at?.[2] ?? "").trim();
        if (GROUPING.has(name)) {
          frame = "group";
        } else if (name.endsWith("keyframes")) {
          if (!rest.startsWith("ph-")) {
            violations.push({ line: preludeLine, text, reason: "@keyframes name must start with ph-" });
          }
        } else {
          violations.push({ line: preludeLine, text, reason: `@${name} is global; not allowed in phone CSS` });
        }
      } else {
        frame = "style";
        rules += 1;
        for (const selector of splitSelectors(text)) {
          if (!isScoped(selector)) {
            violations.push({ line: preludeLine, text: selector, reason: 'not scoped under .phone or html[data-surface="phone"]' });
          }
        }
      }
      stack.push(frame);
      prelude = "";
      continue;
    }
    if (ch === "}") {
      if (stack.length > 1) stack.pop();
      prelude = "";
      continue;
    }
    if (ch === ";") {
      // End of a declaration or a block-less at-rule (@import, @charset ...).
      const text = prelude.trim();
      if (text.startsWith("@") && (stack[stack.length - 1] === "top" || stack[stack.length - 1] === "group")) {
        violations.push({ line: preludeLine, text, reason: "global at-rule not allowed in phone CSS" });
      }
      prelude = "";
      continue;
    }
    if (prelude.trim().length === 0 && !/\s/.test(ch)) preludeLine = line;
    prelude += ch;
  }
  if (stack.length !== 1) violations.push({ line, text: "<eof>", reason: "unbalanced braces" });
  return { rules, violations };
}

test("the parser flags unscoped rules (self-check)", () => {
  const bad = `
    /* .comment { } is ignored */
    .phone .ok, html[data-surface="phone"] body { color: red; }
    .phoneish { color: red; }
    body { margin: 0; }
    .phone .a, .b { color: red; }
    @media (max-width: 500px) {
      .phone .fine { color: red; }
      .row { color: red; }
    }
    @supports (display: grid) { @media print { .deep { color: red; } } }
    @keyframes pulse { 0%, 100% { opacity: 1; } }
    @keyframes ph-ok { from { opacity: 0; } to { opacity: 1; } }
    .phone :is(.x, .y) { color: red; }
    .phone .content::after { content: "}"; }
    .after-string { color: red; }
  `;
  const { violations } = lintCss(bad);
  expect(violations.map((v) => v.text)).toEqual([
    ".phoneish",
    "body",
    ".b",
    ".row",
    ".deep",
    "@keyframes pulse",
    ".after-string",
  ]);

  const good = `.phone .a { color: red; } @media (orientation: landscape) { html[data-surface='phone'] .b { x: y; } }`;
  expect(lintCss(good)).toEqual({ rules: 2, violations: [] });
});

test("every rule in src/phone/*.css is scoped to the phone", () => {
  const files = readdirSync(PHONE_DIR).filter((f) => f.endsWith(".css"));
  expect(files.length, "phone CSS files found").toBeGreaterThan(0);
  let total = 0;
  const problems: string[] = [];
  for (const file of files) {
    const { rules, violations } = lintCss(readFileSync(PHONE_DIR + file, "utf8"));
    total += rules;
    for (const v of violations) problems.push(`${file}:${v.line} ${v.text} (${v.reason})`);
  }
  // A parser that silently saw nothing would pass trivially.
  expect(total, "style rules parsed").toBeGreaterThan(100);
  expect(problems).toEqual([]);
});
