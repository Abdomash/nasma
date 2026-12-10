---
name: design
description: The design mindset for NASMA's viewer, figures and terminal output, and where each piece of design information lives. Use before any visual, layout, copy or chart work.
---

# Design

The interface is a measuring instrument: plain, exact and quiet. When a case isn't covered, decide
by that sentence. The rules behind it are in [brand.md](brand.md) ("The interface", "Charts",
"The terminal", "The name"). Read the section you need rather than working from memory.

## Mindset

- One thing leads each screen. Use few words, and write figures with their units ("92%, 12 of 13",
  "1:30 to recover").
- Show concrete things, not abstract scales. If a bar, a row of dots or a gauge needs a legend to
  read, it's the wrong choice.
- Every status has a mark or a word as well as a colour, and nothing important appears only on
  hover or in motion. Figures are screenshots in the light theme.
- Keep spacing even and let pictures run full width where it fits.
- Don't invent a design. If the sources below don't cover what you're building, say so and ask. For a
  new direction, show two or three options (screenshots with `scripts/drive`) before building one.
- Don't rename things or change the theme unless the task says to.

## Where things live

| What | Where |
|---|---|
| Colours, sizes, weights, corners (tokens) | `viewer/src/index.css`, enforced by `viewer/src/tokens.test.ts` |
| Components | `viewer/src/components/ui/` (shadcn-style, on Base UI), `components/StatusMark.tsx`, `OrgMark.tsx` |
| Logo and mark | `docs/brand/` (sources), `viewer/src/components/Logo.tsx`, `viewer/public/favicon.svg` |
| Copy, shortcuts and page behaviour | `viewer/README.md` (keep it in step with the app) |
| Chart style for papers and talks | [brand.md](brand.md), "Charts" |
| The current look | the running app (`pnpm dev`) and `viewer/docs/screenshots/` |

The running app is the visual reference. Match what's on screen before adding anything new.
