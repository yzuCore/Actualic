# Actualic brand kit

This kit is shared by `actualic.net` and `dashboard.actualic.net`. It is made of plain CSS, a small optional script and generated images. It needs no build step, fonts, CDN or inline code, so it loads under the dashboard's Content-Security-Policy as it is.

To see everything in one place, serve this folder and open `preview/`. Then use the theme toggle, the replay button and the loading-screen demo.

| File | What it is |
| --- | --- |
| `tokens.css` | Colour, type, spacing, radius, shadow, motion and logo-timing tokens. Dark is the default; `data-theme="light"` on `<html>` switches to the light theme. |
| `base.css` | Reset, body text, links, focus ring, `.ac-icon` and `.ac-visually-hidden`. |
| `logo.css` | Generated from the logo artwork: the layered logo and its animation. Do not edit it by hand. |
| `loader.css` | `.ac-loader`, an inline spinner, and `.ac-splash`, a full-screen loading screen. |
| `logo.js` | Optional. It pauses animated logos that are off-screen or in a hidden tab, and wires up replay buttons. |
| `assets/` | Generated wordmarks, letter layers, mark, favicons, app icons and the link preview image. |
| `source/` | The supplied logo files, unchanged. |
| `tools/build_brand.py` | Regenerates `assets/` and `logo.css` from `source/`. |

## Logo

The logo markup is the same in every mode:

```html
<span class="ac-logo ac-logo--once" role="img" aria-label="Actualic">
  <span class="ac-logo__icon"></span>
  <span class="ac-logo__clip ac-logo__clip--1"><span class="ac-logo__glyph ac-logo__glyph--1"></span></span>
  <!-- … clip and glyph 2 to 6 … -->
  <span class="ac-logo__clip ac-logo__clip--7"><span class="ac-logo__glyph ac-logo__glyph--7"></span></span>
</span>
```

Modes:

- **No modifier: still.** The full wordmark is drawn, with no motion. Use it for headers and footers.
- **`.ac-logo--once`.** The star-and-"a" icon enters, then the letters extend once and stay. Use it for the hero and the first load.
- **`.ac-logo--loop`.** The signature loop, used only on loading screens:
  1. The icon enters (400 ms).
  2. The letters slide out left to right (900 ms).
  3. The wordmark holds (1,800 ms).
  4. The letters slide back from the final "c" (900 ms).
  5. The icon rests alone (600 ms), then the loop repeats.

Options:

- **`.ac-logo--glow`** adds the soft purple glow. It is softer in the light theme.
- **Size:** set `--ac-logo-width` (default `12rem`). The height follows the artwork's aspect ratio, so the logo never shifts the layout while it animates.
- **Replay:** give a once logo an `id`, then add a button with `data-ac-logo-replay aria-controls="that-id"`.

Theme rules:

- On the dark theme the logo uses the dark wordmark. On the light theme it uses the light wordmark.
- `.ac-logo--on-dark` and `.ac-logo--on-light` force one or the other, for a surface whose colour does not follow the theme.
- **Keep the light wordmark on white or near-white.** Its star is a pale lavender outline that disappears on tinted or mid-tone surfaces. On anything darker, use the dark wordmark.

Accessibility:

- The logo is one image named "Actualic". Its pieces are presentational.
- With `prefers-reduced-motion: reduce`, every mode shows the still wordmark.
- `logo.js` stops looping logos that nobody can see.

## Loading indicators

```html
<span class="ac-loader" role="status">
  <span class="ac-loader__ring"></span><span class="ac-loader__mark"></span>
  <span class="ac-visually-hidden">Loading</span>
</span>
```

- **Sizes:** `.ac-loader--sm` (1.5 rem), default (2.5 rem) and `.ac-loader--lg` (4 rem).
- **Light theme:** the mark is pale lavender, so the loader switches to the dark app-icon tile.
- **Splash screen:** `.ac-splash` wraps a `.ac-logo--loop` and an `.ac-splash__status` line. Add `.is-done` to fade it out; that also pauses its logo.

## Colour and type

Brand colours:

- The lavender, violet and purple steps are sampled from the wordmark, left to right.
- `--ac-purple-700` (#7A27EC) is the electric purple of the final "c". It is the accent and the primary button colour, used with white text.

Status colours:

- They match the bot's embed colours: success #57F287, danger #ED4245, warning #F0B232, info #5865F2.
- Text variants (`--ac-danger-text`, `--ac-info-text`, and the light-theme values) meet WCAG AA on their backgrounds. The preview page shows the live contrast ratio of every swatch.

Type uses the system font stack. No web fonts are downloaded.

## Icons

The icons on the preview page are drawn in the Lucide style: a 24 × 24 grid, a 2 px stroke, round caps and joins, and `currentColor`. Use them through `.ac-icon` on an inline `<svg viewBox="0 0 24 24" aria-hidden="true">`.

They were drawn by hand rather than copied from Lucide, because vendoring the Lucide package needs approval to download it. If it is vendored later, keep the files local (no CDN) and keep its ISC licence alongside them.

## Rebuilding

From the repository root:

```
py -3.14 web/brand/tools/build_brand.py
py -3.14 -B -m unittest tests.test_brand_kit
```

The script needs Pillow and NumPy. It:

1. Removes the flat backgrounds without redrawing anything.
2. Splits each wordmark into the icon and seven letter layers.
3. Renders the icons and the link preview.
4. Rewrites `logo.css` from the timings at the top of the script.

If you change a timing there, change the matching `--ac-logo-*` token in `tokens.css`; the tests check that they agree.

## Known limits

- **Low-resolution wordmarks.** The supplied wordmarks are only 434 × 168 px, so the logo looks soft above about 400 px wide or on high-density screens at large sizes. The mark is 1254 px and is fine.
  - Vector (SVG) or high-resolution wordmark artwork would fix this.
  - To use it, replace the files in `source/` (keeping their names) and rerun the script.
- **Background removal.** The wordmarks were supplied on flat black and white backgrounds, so the transparency is recovered from them. Faint compression specks around the letters were dropped. The tests check that the result, placed back on its original background, matches the supplied file closely.
