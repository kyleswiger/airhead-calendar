# Color themes contract

Issue [#56](https://github.com/kyleswiger/airhead-calendar/issues/56). The phone offers a
small set of color themes. Frontend only: no backend, no infra, nothing stored on a server.

## Owner decisions (2026-12-30)

| # | Question | Decision |
|---|---|---|
| 4 | Which themes? | Five: the current dark (default), one light, and three others. |
| 5 | Does the kitchen screen get a picker? | No. The picker is on the phone only. |
| 6 | A light theme on the kitchen screen? | Not for now. The kitchen screen stays on the current dark theme until a real-device check. |

## Themes

| Id | Label | Scheme |
|---|---|---|
| `dark` | Dark | dark; today's palette, unchanged, and the default |
| `light` | Light | light |
| `midnight` | Midnight | dark, blue-black |
| `forest` | Forest | dark, green |
| `sand` | Sand | light, warm |

## Ground rules

1. **One place.** Every theme is a set of values for the existing variables (`--bg`, `--fg`,
   `--muted`, `--line`, `--surface`, `--surface-hi`, `--warn`, `--danger`, `--ok`, and any
   variable added to replace a hard-coded color), plus `color-scheme` and a browser-bar
   color. They are all defined in one file.
2. **The default is byte-for-byte today's look.** With no choice stored, every surface
   renders as it does now.
3. **The choice is per device.** It is kept in `localStorage` under `airhead.theme`. There
   is no account setting.
4. **No flash.** The stored theme is applied before first paint, by a small inline script in
   `index.html`, not after React mounts.
5. **The kitchen screen ignores the stored choice.** A stored theme applies only where the
   phone shell runs. A device that shows the kiosk shell renders `dark`, whatever is in its
   storage, so a tablet that flips between shells cannot carry a light theme onto the wall.
6. **`?theme=<id>` pins a theme on any surface**, like `?surface=kiosk` pins a shell. It is
   the household's way to set the kitchen screen's theme without a tap on the wall. An
   unknown id is ignored. The pin is not remembered, so the kitchen screen's address must
   keep the parameter. Picking a theme in the phone's picker while pinned wins and drops
   the parameter from the address.
7. **Contrast.** In every theme, `--fg` on `--bg`, `--fg` on `--surface`, `--fg` on
   `--surface-hi` and `--muted` on `--bg` are at least 4.5 to 1. A test checks it from the
   theme definitions.
8. **Meaning does not change.** Member colors, tier colors and what warn, danger and ok
   stand for are the same in every theme. The kiosk size rules in `index.css` are untouched.
9. **`theme-color` follows the theme.** The `<meta name="theme-color">` tag is updated with
   the theme, before first paint too. `manifest.json` keeps its fixed color.
10. **Phone CSS stays scoped.** Phone rules live in `frontend/src/phone/*.css` and start
    with `.phone` or `html[data-surface="phone"]`. Theme variable sets are not phone rules
    and are selected by `html[data-theme="<id>"]`.

## The picker

In the phone's Settings sheet, opened from a "Settings" button in the phone header. It
shows the five themes as labelled swatches, the current one marked. A tap applies it at
once and stores it. The sheet is offered in every realm, the public demo included: a theme
touches nothing but the device.

The sheet takes more sections as children, for settings that come later.

## Out of scope

Per-member themes stored on the server, a custom color picker, a picker on the kitchen
screen, following the system's light or dark setting, tier or event colors.
