import { defineConfig } from "@playwright/test";

import { sized } from "./e2e/sized";

/**
 * Phone + kiosk smoke suite (`npm run test:e2e`).
 *
 * Always fixture mode: the bundle is built with `VITE_API_BASE` empty, so the
 * app renders the bundled sample household (Alex, Sam, Riley) and never talks
 * to a real API. The agent turn has no fixture branch, so every test that
 * sends a message stubs `/api/agent/turn` (see `e2e/helpers.ts`), and a guard
 * fails any test that makes a non-localhost request.
 *
 * Chromium only. No screenshot comparisons: fonts differ between machines.
 */

const PORT = 4173;
const isCI = !!process.env["CI"];

export default defineConfig({
  testDir: "e2e",
  fullyParallel: true,
  forbidOnly: isCI,
  retries: isCI ? 1 : 0,
  reporter: isCI ? [["list"], ["github"]] : "list",
  timeout: 15_000,
  expect: { timeout: 3_000 },
  use: {
    baseURL: `http://localhost:${PORT}`,
    browserName: "chromium",
    locale: "en-US",
    timezoneId: "America/New_York",
    trace: "retain-on-failure",
    serviceWorkers: "block",
  },
  projects: [
    {
      name: "phone",
      testMatch: /phone\.spec\.ts$/,
      use: {
        // `screen` and `reducedMotion` are context options, not test options;
        // a `test.use({ contextOptions })` replaces this object, so use `sized()`.
        ...sized({ width: 390, height: 844 }),
        isMobile: true,
        hasTouch: true,
        deviceScaleFactor: 2,
      },
    },
    {
      name: "kiosk",
      // The CSS scope lint lives here: it exists to protect the kiosk.
      testMatch: /(kiosk|css-scope)\.spec\.ts$/,
      use: {
        ...sized({ width: 1280, height: 800 }),
        isMobile: false,
        hasTouch: false,
        deviceScaleFactor: 1,
      },
    },
    {
      name: "responsive",
      // Both shells at every supported size; the spec sets each viewport itself.
      testMatch: /responsive\.spec\.ts$/,
      use: {
        ...sized({ width: 1133, height: 744 }),
        // Not `isMobile`: that would let a page wider than the screen grow `innerWidth` and hide the overflow.
        isMobile: false,
        hasTouch: true,
        deviceScaleFactor: 1,
      },
    },
  ],
  webServer: {
    command: `npm run build && npx vite preview --port ${PORT} --strictPort`,
    url: `http://localhost:${PORT}`,
    // Fixture mode, whatever the developer's shell says.
    env: { VITE_API_BASE: "" },
    reuseExistingServer: !isCI,
    timeout: 120_000,
    stdout: "ignore",
    stderr: "pipe",
  },
});
