import type { ReactNode } from "react";

/**
 * The agent's reply text with `**bold**` and `*italic*` shown as such.
 *
 * Only React elements are built, never HTML, so a reply containing tags shows
 * them as text. Anything else (lists, headings, links, a lone asterisk) is left
 * exactly as sent. Line breaks come from `white-space: pre-wrap` on the bubble.
 * Used for agent replies only: your own messages and errors stay plain.
 */

// An opener must touch a word and so must its closer, which keeps "2 * 3 * 4"
// and "* item" bullets literal. Matches stay on one line.
const BOLD = /\*\*(?=[^\s*])(.+?)(?<=[^\s*])\*\*/g;
const ITALIC = /\*(?=[^\s*])([^*\n]+?)(?<=[^\s*])\*/g;

function italics(text: string, key: string): ReactNode[] {
  const out: ReactNode[] = [];
  let last = 0;
  for (const m of text.matchAll(ITALIC)) {
    if (m.index > last) out.push(text.slice(last, m.index));
    out.push(<em key={`${key}i${m.index}`}>{m[1]}</em>);
    last = m.index + m[0].length;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}

export function RichText({ text }: { text: string }) {
  const out: ReactNode[] = [];
  let last = 0;
  for (const m of text.matchAll(BOLD)) {
    if (m.index > last) out.push(...italics(text.slice(last, m.index), `t${last}`));
    out.push(<strong key={`b${m.index}`}>{italics(m[1] ?? "", `b${m.index}`)}</strong>);
    last = m.index + m[0].length;
  }
  if (last < text.length) out.push(...italics(text.slice(last), `t${last}`));
  return <>{out}</>;
}
