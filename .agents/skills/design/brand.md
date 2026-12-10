# NASMA brand

<img src="../../../docs/brand/nasma-logo-ink.svg#gh-light-mode-only" alt="nasma" height="72">
<img src="../../../docs/brand/nasma-logo-mist.svg#gh-dark-mode-only" alt="nasma" height="72">

*Nasma* (نسمة) is Arabic for a breeze. The mark is a tile crossed by two
currents. They cut it into three adjacent bands, the way several organizations
share one network, and they run side by side without touching, the way each
agent keeps to its own equipment. Read as a sign, the pair is ≈, "almost
equal": an emulated network standing in for a real one.

## Files

The files are in `docs/brand/`.

| File | Use |
|---|---|
| `nasma-logo-*.svg` | Mark and wordmark together. The default. |
| `nasma-mark-*.svg` | The mark alone: icons, avatars, anything square or under 20 px high. |
| `nasma-wordmark-*.svg` | The wordmark alone, where the mark is already close by. |

Each comes in `ink` for light backgrounds and `mist` for dark ones. The
wordmark is outlined, so no file needs a font installed.

The logo heads the main `README.md` and the docs' home page, and the viewer
draws the mark and the logo in `viewer/src/components/Logo.tsx`.
`favicon.svg` switches between Ink and Mist with the system theme; the
viewer's copy is `viewer/public/favicon.svg`. Change the files in `docs/brand/` first,
then those copies.

## Construction

![Construction of the mark and the logo](../../../docs/brand/guide/construction.svg)

Everything is measured in one unit, `u`, a twelfth of the tile.

- The tile is 12u square with 3u corners.
- The two lines are 1u thick and 1u apart.
- Every curve is an arc about the same centres, which sit 6u apart and 4u
  above and below the midline. The band between the lines has radius 5u,
  which makes a 3-4-5 triangle.
- The wordmark is Sora Regular. Its x-height is 6u, level with the straight
  part of the tile's side. It starts 4u from the tile, and its stems are as
  thick as the lines.

## Clear space and size

![Clear space and minimum size](../../../docs/brand/guide/clear-space.svg)

Keep 3u clear on every side, which is one corner radius. The logo works down
to 20 px high and the mark down to 16 px. Below 20 px, use the mark alone.

## Colour

![Ink, Paper, Night and Mist](../../../docs/brand/guide/colour.svg)

The brand is two neutrals per theme: Ink on Paper in the light theme, Mist
on Night in the dark one. The logo is Ink on light backgrounds and Mist on
dark ones, and nothing else. There is no accent colour.

In the viewer, the neutrals anchor every token (`viewer/src/index.css`, checked
by `viewer/src/tokens.test.ts`):

| Token | Light | Dark | Use |
|---|---|---|---|
| page | `#f3f2ef` Paper | `#141413` Night | the page, the canvas |
| panel | `#ffffff` | `#1f1f1d` | the one raised surface: sidebar, cards, the events column |
| text | `#1d1d1b` Ink | `#ededeb` Mist | all text, the focus ring, a selected item's fill, the primary action |
| secondary | `#55544f` | `#b4b3ae` | second lines, labels, units |
| outline | `#8a8881` | `#7f7e78` | an outline that alone shows a control, a link or a device: 3:1 or more |
| border | `#c4c2bb` | `#4a4945` | the edge of every region: 1.5:1 or more |
| faint | `#a6a49d` | `#5f5e59` | disabled controls and decorative marks only, never text |

Both text tones are at least 4.5:1 on both surfaces in both themes. Text is
never dimmed with opacity.

Hue appears only as data, and every hue is at least 4.5:1 on both surfaces:

| Meaning | Light | Dark | Always with |
|---|---|---|---|
| recovered | `#16784a` green | `#4cc38a` | a filled mark, or the word |
| fault, failure | `#c4262c` red | `#ff6b6b` | a cross, or the word |
| degraded, partial | `#9a5b00` amber | `#eba340` | a half-filled mark or a dashed line, or the word |

An invalid episode is not scored, so it takes no hue: a grey dash, or the word.

Organizations take the next six hues, in topology order, none shared with
status. Each also has a marker shape, so the first six read apart in
greyscale; past six, the shape steps on, so the first 36 are each a
different pair. An organization's colour always appears next to its name.

| Org | Light | Dark | Shape |
|---|---|---|---|
| 1 | `#1f62d6` blue | `#6ea4ff` | circle |
| 2 | `#b5308a` magenta | `#f478d0` | square |
| 3 | `#7442d6` violet | `#9f97ff` | diamond |
| 4 | `#00779a` teal | `#3cc4dc` | triangle |
| 5 | `#4338ca` indigo | `#7f8cff` | hexagon |
| 6 | `#8c2a7a` plum | `#ef8ff0` | pentagon |

The order keeps neighbours apart: each hue is at least 15 OKLab ΔE (×100)
from the next, the wrap from 6 back to 1 included, and in the light theme
neighbours also stay apart for colour-blind readers. The dark hues are
lighter, so they pass 4.5:1 as text on Night; there, magenta next to violet
is close for protanopes, which is one reason the shape always goes with the
hue.

![Status and organization palettes](../../../docs/brand/guide/palette.svg)

Code has no hue: comments in the secondary tone, keys and keywords in
semibold.

## Type

![Sora Regular](../../../docs/brand/guide/type.svg)

| Role | Typeface |
|---|---|
| Wordmark | [Sora](https://fonts.google.com/specimen/Sora) Regular, under the SIL Open Font License |
| Interface, headings, text | [Inter](https://rsms.me/inter/), Regular and SemiBold |
| Code, commands | [JetBrains Mono](https://www.jetbrains.com/lp/mono/), Regular and SemiBold |

The viewer bundles Inter and JetBrains Mono, so nothing is fetched from the
network. Sora is only the wordmark's typeface. It was chosen because its stems
match the mark's lines at logo size, and the wordmark is outlined, so nothing
in the repository loads it. Outside the repository, such as on slides, posters
or a paper, Sora Regular may set a title next to the logo.

The interface uses five sizes and two weights, in sentence case, with
tabular numerals wherever numbers align or change:

| Size | Use |
|---|---|
| 12 px | the floor: units, timestamps, column heads, canvas labels at 100% zoom |
| 14 px | the base: all interface text |
| 16 px | docs prose, in a measure of 65 to 80 characters |
| 20 px | page titles, docs section heads |
| 28 px | docs page titles, headline numbers |

## The interface

The interface is a measuring instrument: plain, exact and quiet. Every mark on
screen is a reading or a control. Solid where it matters, empty elsewhere.
When two rules conflict, or a case is not covered, decide by that sentence.
Its priorities, in order: legibility, ease of use, cleanliness.

From the logo it takes weight and geometry, not the wave motif:

- **Weight.** Few greys and strong text. A solid Ink fill marks the selected
  item, the primary action and the key number.
- **One unit.** Spacing and sizes are multiples of 4 px.
- **One corner rule.** A control's corner radius is a quarter of its height,
  as the tile's is: 6 px at 24 px high, 8 px at 32 px, 10 px at 40 px. Panels
  stop at 12 px. Pills only for status badges and the play button.
- **One stroke ratio.** Icons are Lucide outlines at their default stroke, a
  twelfth of the icon's box, as the mark's lines are a twelfth of the tile. A
  filled icon means a state, such as playing or selected.
- **Two surfaces.** The page and one raised panel, each region edged by a
  1 px border. A hover tint is a state, not a third surface. Only what floats
  (menus, tooltips, cards over the canvas) casts a shadow; nothing has an
  inset shadow.
- **Focus** is a 2 px Ink ring on everything interactive. **Links** are
  underlined. A chip can be clicked; a label that cannot is plain text.
- **Motion** may stay lively, but no state is shown by motion alone: every
  animated state also has a static mark, because figures are screenshots.
  `prefers-reduced-motion` stills it all.

## Charts

![An example chart: recovery rate by treatment](../../../docs/brand/guide/chart.svg)

For plots made outside the viewer, for a paper, a talk or a report. The
viewer's figure is its replay saved as SVG in the light theme, or a screenshot
for the panes the SVG leaves out, so nothing important in it appears only on
hover, and every status reads in greyscale.

- **Type.** Inter, at 12 px or more for ticks and labels, 14 px for values,
  16 px semibold for the title. Sentence case.
- **Ground and axes.** Paper (`#f3f2ef`) or white, with axes and text in Ink.
  Gridlines in the border grey (`#c4c2bb`), only as many as the reader needs.
- **One measure, one colour.** A single series is Ink. Hue is data, as in the
  viewer: the status palette for outcomes (recovered, failed, partial), the
  organization palette, in its order and with its shapes as markers, for
  organizations. Never a status colour for anything else.
- **Labels on the data** where they fit (the value, and the count it comes
  from: "92%, 12 of 13"), a legend only where they don't.
- **One axis.** Two measures on different scales are two charts.
- **Dark versions** use Night, Mist and the dark palette, not an inverted image.

## The terminal

The `nasma` command keeps Typer's standard help and error panels, so its
usage reads like any other modern command line. Everything it prints itself,
such as `nasma doctor`'s report, follows the first three rules. The rest are
for an interactive mode (guided prompts and a live view of a run) when it comes:

- **Tones.** The terminal's own foreground and background, plus one dimmer
  tone for secondary text. Never set a background colour.
- **Hue only for status**, from the terminal's own green, red and yellow,
  always next to the word (`recovered`, `failed`, `degraded`). Organizations
  are named, never coloured.
- **Structure** comes from alignment and blank lines. No boxes.
- **Every screen** starts with `≈ nasma` and the version, and ends with one
  footer line listing the keys.
- **A prompt** asks one thing at a time, shows its default, and ends by
  printing the plain command it built, so it can be rerun or scripted.
- **The live view** is one line per worker and one line of totals, redrawn in
  place. Piped, or under `NO_COLOR`, it falls back to today's appended lines.

## The name

- **NASMA** in running text. It is an acronym: Network Assurance Sandbox for
  Multi-Agents.
- `nasma`, lowercase, for the command, the package and the logo.
- Where an image can't go, such as a terminal banner, write `≈ nasma`.

## Don't

![Ways not to use the logo](../../../docs/brand/guide/misuse.svg)
