---
name: release-poster
description: Create or restyle a Patchbay release poster with GPT Image using real desktop screenshots as references. Use for version previews, release visuals, Telegram or WhatsApp announcements, EN/RU captions and post kits. Also supports exact screenshot collages.
---

# Patchbay release poster

For an image request, use **$imagegen** to generate the complete 4:5 poster,
including the type and interface. For a channel announcement, also prepare
English and Russian captions. For copy alone, skip image generation. Use the
[HTML collage](#exact-screenshot-collage) when the user requests original
screenshot pixels or an exact reproduction.

## Cover the release

Read `docs/release-notes/v<version>.md` and compare the target with the
previous release tag. For an unreleased draft, check all merged changes,
mark a proposed version **PREVIEW** and omit download links.

Default to a **release overview**. Group changes by what players can do.
Lead with the most significant addition. Say explicitly what is **new**,
describe what it includes and show how a player would use it. For a new
recording library, name the instruments and describe the playing in each
set. Distinguish the recordings from the controls used to preview them.
Keep two or three other highlights visible when available. Give each a
short benefit and a matching visual. Use the footer for an important
platform fix or compatibility detail and the caption for remaining changes.
Keep existing capabilities such as the MCP launcher separate from new work.
Use a single-feature spotlight only when requested or for a single-topic release.

## Capture real references

Use the current Patchbay desktop UI. Check existing `docs/patchbay/*.png`
against the target build before reuse. Otherwise capture the running app
or its built renderer at 2×–4× with fonts loaded. For offline features such
as riff previews, no device is required. For live readings use a real session
and verify the device, connection mode and values. Keep fixtures out of claims
about measured results.

To drive the installed build over CDP on macOS, launch it with a debugging port.

```bash
open -a /Applications/Patchbay.app --args --remote-debugging-port=9333
```

Capture one tightly framed detail per visible workflow, with complete labels
and rows. Measure
the element with `getBoundingClientRect()`. Use CSS pixels for a browser
screenshot clip or multiply by device scale for a source pixel crop. Include
a wordmark reference if needed. Inspect **each** reference
before sending. Exclude private paths, accounts, identifiers, unrelated
projects and stale versions. Recapture a clean state if necessary.

## Generate the final poster

Read the **imagegen** skill from the active skills catalog. Use the built-in
`image_gen` tool. Pass the inspected PNGs in `referenced_image_paths` and
assign each a numbered role in the prompt. Attach the actual screenshot
even if a previous generation already includes it. If needed, generate a
text-free background first and include it as an additional reference in
the final call. The final image must come directly from GPT Image. If the
tool or screenshots are missing, report the gap before substituting a collage.

Adapt this brief. Repeat the UI line for each workflow, name its location
and match the order of the attachments. Delete unused roles.

```text
Create a finished full-bleed vertical 4:5 Patchbay poster at high resolution.
Image 1 — real UI. Reproduce the complete crop once, large, sharp, front-facing
and undistorted. Preserve controls, waveforms, labels and values: "<transcript>".
Image 2 — use only the Patchbay wordmark, cream Patch and italic amber bay.
Image 3 — background artwork. Preserve <specific subject and lighting>.
Masthead: Patchbay and "<version / preview status>".
Headline: "<new addition>". Description: "<specific contents and use>".
Pair each UI detail with its own
short exact benefit. Footer: "<verified fix or compatibility>".
Use warm black #12100d, amber #ffa028, cream, bold Bricolage Grotesque
and Martian Mono accents. Leave negative space around the headline and UI.
Make the story legible at 400 px wide. No extra text, invented controls,
duplicate screens, device frames or watermarks.
```

Compare the result with the originals at full size. Check spelling, version,
branding, physical hardware, every UI label, value, waveform and control.
For recognizable instruments, include a real full-body reference and check
the silhouette, pickup angles, bridge, knob shape, spacing and labels against
it. Preserve intentional headline overlap. Keep the instrument's contour
continuous behind the lettering and check that the text stays legible.
At 400 px wide check that a reader can identify what was added, what it
contains and the other changes without reading the small UI labels.
For errors, retry with the generated poster and original screenshots, naming
the specific correction and what to preserve. Disclose remaining differences.
A generated interface is an illustration, even when the text matches.

Keep the native PNG, references and exact prompt in a local draft directory
under `build/`. Report the actual dimensions. For a post kit, capture a separate
400 px wide preview of the PNG in a browser. Keep the master untouched.

## Exact screenshot collage

Use the original screenshot files and the existing renderer for this path.

### Choose the zoomed detail

At chat-column size a whole app window is texture — pleasant, unreadable, and it
proves nothing. What lands is **one control, blown up**: the device card, the
mode selector, the reports/s readout. Crop it tight and give it the accent glow.

**Measure the crop, never eyeball it.** Uneven padding around a control is
instantly visible once it is floating on a dark ground. Two ways:

```bash
# by accent colour, when the control is painted with it
python3 .claude/skills/release-poster/scripts/find-control.py docs/patchbay/console.png --pad 26
# ...or ask the DOM, which is exact and works for controls the accent misses
#    (the mode selector's active pill is a background tint, not a fill)
```

Getting the box off `getBoundingClientRect()` and multiplying by the DPR is the
reliable route here — the app is ours, so the element is addressable.

**Do not zoom something that is already legible in a fragment.** A plate that
repeats the fragment behind it reads as a duplicate. The first attempt zoomed
Home's signal path with Home in the big slot; the device card from Console works
because at 430 px that card is texture.

### Compose

Start from `assets/poster-template.html`. Replace `__REPO__` with the repo path
(the brand fonts load from `app/node_modules/@fontsource-variable/…`),
`__SHOTS__` with the prepped fragment directory, `__VERSION__` with the tag.

The direction is a **studio contact sheet**: fragments pinned at angles, deep
shadows, a warm stage bloom, mono annotations like a producer's markup. Palette
and faces are the app's own tokens (`--sz-accent #ffa028`, `--sz-bg #12100d`,
Bricolage Grotesque, Martian Mono). Do not invent a palette; the product has one.

**Minimum sizes on the 1024-wide canvas** (a chat renders it ~400 px, so divide
by ~2.5 for what the reader gets):

| element | size | why |
| --- | --- | --- |
| headline | 90–100 px | the only thing guaranteed to be read |
| subhead | 34–38 px | one line, not two |
| bullets | 30–34 px | three lines, ≤ 6 words each |
| mono labels | 22–25 px | below this they are decoration |

Composition rules that came from getting them wrong here:

- **Never cut a fragment mid-word.** A plate sliced through text reads as a
  broken export. The first draft had the Home window at `left: -74px`, through
  its own wordmark. Remember the rotation swings the corners ~13 px further out
  than the `left` value suggests, so the inset has to clear that too.
- **A window fragment keeps its own aspect.** These are 1960×1432 (ratio 1.369).
  Set a width and let the height follow; never crop one shorter to fit a box, or
  it stops reading as a window.
- **Keep the collage in its own fixed-height box**, or fragments land on the
  bullets and hide them.

The template's collage CSS is split into a **STRUCTURE** block and a
**POSITION** block. Re-compose POSITION freely; keep STRUCTURE verbatim.

### Resize once and render 1:1

A soft poster is the most common failure, and the cause is always the same — the
same pixels resampled two or three times. Do the reduction **once**, before
rendering:

```bash
bash .claude/skills/release-poster/scripts/prep-fragments.sh <shots> <shots-1x> \
     .claude/skills/release-poster/assets/fragment-widths.json
node .claude/skills/release-poster/scripts/check-widths.cjs <poster.html> \
     .claude/skills/release-poster/assets/fragment-widths.json     # want: ALL FRAGMENTS 1:1
node .claude/skills/release-poster/scripts/render.cjs <poster.html> <out> v<version>-poster [--2x]
```

If you move a fragment or change its width in the CSS, change it in
`fragment-widths.json` too. They are two halves of one rule.

`render.cjs` needs `playwright-core` (an `app/` devDependency, so it never
reaches the shipped asar) and its Chromium:

```bash
cd app && npm i && npx playwright install chromium
```

**Do not swap it for Electron**, tempting as it is given Electron is already
here. Its offscreen `capturePage()` returns at the host's Retina scale and
ignores `force-device-scale-factor`, so a "1024×1280" render silently comes out
2048×2560 with every fragment resampled 2× — precisely the softness
`prep-fragments.sh` exists to prevent. That was tried and reverted.

Check the 400 px preview for readable copy, version and zoomed control.

## The post text

English and Russian, both. Plain and warm, no marketing throat-clearing.

Telegram allows **1024 characters on a photo caption**; aim well under. Shape:

```
🎸 Patchbay v<version> — <the tagline, lowercased into a sentence>

<the problem a guitarist hears or runs into, and how the main feature helps>

<the next major problem solved, with a concrete way to try it>

macOS · Windows · <verified devices and CorOS versions>
⬇ [Windows](<exe url>) · [Mac — Apple silicon](<arm64 dmg>) · [Mac — Intel](<x64 dmg>) · [all builds](<releases/latest>)
```

**Put the links IN the text.** A caption may carry `[label](https://…)`, and it
costs the LABEL, never the URL — Telegram's link entities sit outside the
1024-character budget, so four links are cheaper than one spelled-out URL.

Count what Telegram counts: the visible text, in UTF-16 units, with the URLs
stripped out. `make-post-kit.cjs` reports it.

Write from the player's side: "Ask Claude for a tone and it builds it on the
device" — not "the MCP server exposes preset construction". Sizes and times earn
their place ("about eight seconds", "82 MB"); adjectives do not.

For a product introduction, explain that Patchbay launches qc-mcp so a
connected AI assistant can work with the player's Quad Cortex.

## Assemble a post kit for a published release

Build the download list from the release itself — asset names carry the version
and the release decides them, so a link typed from memory is a 404 posted to a
channel:

```bash
gh release view v<version> -R lexasoft123/qc-mcp --json tagName,assets > <out>/release.json
```

Turn that into `[{label, file, url, mb}]` at `<out>/dl.json`, keeping only what a
person installs: the Windows `.exe`, both `.dmg`s, and the release page as a last
row. The `.blockmap` files are updater plumbing and do not belong on a post.

```bash
node .claude/skills/release-poster/scripts/make-post-kit.cjs \
  --poster <out>/v<version>-poster.png \
  --preview <out>/v<version>-poster-phone-preview.png \
  --en <out>/caption-en.txt --ru <out>/caption-ru.txt \
  --downloads <out>/dl.json \
  --version v<version> --out <out>/post-kit.html
```

Deliver the local HTML with the poster. Keep the kit, drafts and reference
files out of git. Every GitHub release needs its approved poster in
`docs/release-notes/v<version>-poster.png` and embedded after the opening
paragraph of the matching notes. Use the linked image format in
[Packaging](../../../docs/PACKAGING.md#releasing). Publish only when requested
and verify the poster renders on the public release page.
