import { useEffect, useState } from "react";

/**
 * Keeps the phone shell glued to the part of the screen the person can see.
 *
 * On iOS Safari, iOS home-screen apps and Chrome on Android (108+) the
 * on-screen keyboard shrinks only the *visual* viewport: the layout viewport,
 * `100dvh` and `position: fixed; bottom: 0` all stay where they were, so a
 * composer pinned to the bottom ends up under the keyboard. iOS also scrolls
 * the layout viewport to bring a focused field into view. `visualViewport`
 * reports both (`height`, `offsetTop`), so the shell is sized and placed from
 * it through two custom properties on the root element:
 *
 *   --ph-vvh    visible height in CSS px (fallback in CSS: 100dvh)
 *   --ph-vvtop  how far the visible area is scrolled down the layout viewport
 *
 * `keyboardOpen` is a judgement, not an API: the visible area is markedly
 * shorter than the tallest it has been at this width (pinch zoom is factored
 * out through `scale`) while an editable element has focus.
 */

const ROOT_VARS = ["--ph-vvh", "--ph-vvtop"] as const;
/** Browser toolbars collapsing move the height by ~50-100px; a keyboard by 200+. */
const MAX_THRESHOLD_PX = 150;
const THRESHOLD_FRACTION = 0.25;

function editableFocused(): boolean {
  const el = document.activeElement;
  if (!(el instanceof HTMLElement)) return false;
  if (el.isContentEditable) return true;
  if (el instanceof HTMLTextAreaElement) return !el.readOnly && !el.disabled;
  if (el instanceof HTMLInputElement) {
    const nonText = ["button", "checkbox", "radio", "range", "color", "file", "submit", "reset", "image"];
    return !nonText.includes(el.type) && !el.readOnly && !el.disabled;
  }
  return el instanceof HTMLSelectElement;
}

export interface KeyboardViewport {
  keyboardOpen: boolean;
}

export function useKeyboardViewport(): KeyboardViewport {
  const [keyboardOpen, setKeyboardOpen] = useState(false);

  useEffect(() => {
    const root = document.documentElement;
    const vv = window.visualViewport;
    // Tallest unobstructed height seen at the current width. Rotating the
    // phone changes the width and starts over.
    let baselineWidth = window.innerWidth;
    let baseline = 0;
    let frame = 0;

    const measure = () => {
      frame = 0;
      const layoutHeight = root.clientHeight;
      if (window.innerWidth !== baselineWidth) {
        baselineWidth = window.innerWidth;
        baseline = 0;
      }
      if (vv === null) {
        // No API (very old engines): CSS falls back to 100dvh and the
        // keyboard is assumed closed.
        setKeyboardOpen(false);
        return;
      }
      const visible = vv.height * vv.scale;
      baseline = Math.max(baseline, layoutHeight, visible);
      root.style.setProperty("--ph-vvh", `${vv.height}px`);
      root.style.setProperty("--ph-vvtop", `${vv.offsetTop}px`);
      const threshold = Math.min(MAX_THRESHOLD_PX, baseline * THRESHOLD_FRACTION);
      setKeyboardOpen(baseline - visible > threshold && editableFocused());
    };

    const schedule = () => {
      if (frame === 0) frame = window.requestAnimationFrame(measure);
    };

    measure();
    vv?.addEventListener("resize", schedule);
    vv?.addEventListener("scroll", schedule);
    window.addEventListener("resize", schedule);
    // Focus moves before the keyboard animates; re-check on both edges.
    document.addEventListener("focusin", schedule);
    document.addEventListener("focusout", schedule);

    return () => {
      if (frame !== 0) window.cancelAnimationFrame(frame);
      vv?.removeEventListener("resize", schedule);
      vv?.removeEventListener("scroll", schedule);
      window.removeEventListener("resize", schedule);
      document.removeEventListener("focusin", schedule);
      document.removeEventListener("focusout", schedule);
      for (const name of ROOT_VARS) root.style.removeProperty(name);
    };
  }, []);

  return { keyboardOpen };
}
