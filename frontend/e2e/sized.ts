/**
 * Viewport plus a matching emulated `screen` (what `lib/surface.ts` reads),
 * with reduced motion. `screen` and `reducedMotion` exist only as context
 * options, and `test.use({ contextOptions })` replaces the project's object
 * rather than merging, so every size goes through here.
 */
export function sized(size: { width: number; height: number }) {
  return {
    viewport: size,
    contextOptions: { screen: size, reducedMotion: "reduce" as const },
  };
}
