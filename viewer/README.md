# NASMA viewer

A static web app to read the NASMA docs, browse runs and replay episodes on their topology.
Everything runs in the browser: you open a folder from your own disk and nothing
is uploaded.

```sh
cd viewer
pnpm install
pnpm dev           # http://localhost:5173, with ../runs already open
pnpm build         # static site in dist/, for any static host
pnpm preview       # serve dist/ at http://localhost:4173
```

![Replay of an episode](docs/screenshots/replay.png)

Open a `runs/` folder, one experiment folder, or one episode folder (with the
folder button at the foot of the sidebar, or by dropping it on the page).
An episode's outcome is its experiment's last `results.jsonl` row when that
row is final (completed and valid), else its own `summary.json`, which a later
attempt may have written without appending its row. One with neither is
pending, filed under the org its `plan.json` puts the faults in. Episodes
outside the experiment's `planned` list (in `experiment.json`) are left out of
every count, as `nasma report` leaves them out, and the Runs page says how many.
Experiments (folders with `experiment.json` or `results.jsonl`) are found at
any depth, a few folders at a time, and listed as they turn up.
Chrome and Edge read folders in place; other browsers upload them to the page
through a folder picker, still locally. With no folder open, the site starts
on the docs.

`#/demo` opens the demo the site ships with, in place of any open folder, and
replays its first episode; the welcome page has a button for it. The demo is
`public/demo/`: two recovered episodes copied from `runs/` by
`scripts/viewer_demo.py`, one woken by monitor alerts and one by a customer's
ticket, with an `index.json` listing the folders, since a static host lists none.
A link to a place in it starts `#/demo/`, so it reopens the demo when reloaded
or shared. In development, go to `#/` and reload to get back to `../runs`.

The sidebar lists the experiments newest first (or by name), each with a second
line saying when it last ran, its backend, its control when that is not
`standalone`, and its models: `26 Nov · mininet · 2 models`, or
`haiku-5.5 + oracle` when it mixed a model with the scripted oracle. The episode
count reads `21 of 24` while some are unfinished or invalid. A folder holding
several experiments folds into one row, and the one holding the open experiment
opens. An experiment alone in its folder is listed by the folder's name, with
its own first on the line below. "Last run" is when the episode in its last
results row started (rows are appended as episodes finish), else the
experiment's last launch (`invocations` in `experiment.json`). The filter button
next to the heading narrows the list by models (real models, the oracle alone,
or one by name), backend, control and topology, with the values found in the
open folder. Each value's count is what picking it would leave, given the other
filters. A filter appears only when the folder has two values or more for it. A
line under the heading names the filters on, with Clear, and every folder shows
open while a filter is on. The open experiment stays listed even when the
filters leave it out. The order, filters and open folders last as long as the
tab.

Chrome and Edge also remember the folder: a reload opens it again, or, when the
browser asks first, the start page offers "Reopen <folder>": allow it in the
browser's prompt, and choose "Allow on every visit" there to skip the prompt next
time (the page can't change or hide that prompt).
Opening another folder replaces it, and the × next to the folder's name at the
foot of the sidebar closes it and forgets it. The refresh button there reads the
folder again, so new experiments and episodes show up (a folder dropped or
picked in another browser is a snapshot: drop or pick it again). Under
`pnpm dev`, `../runs` opens as before.

A folder Chrome reads from another system is slow to read: from Windows, each
file in WSL (`\\wsl.localhost\...`) costs several milliseconds, and a folder of
runs has thousands. So on a reload the folder shows as it was last time, at once,
and is checked in the background: the foot of the sidebar says "updating…" until
it is done. An experiment whose episodes are all final and whose
`experiment.json` and `results.jsonl` have not changed is not read again, and
when each finished episode started is read once and kept. The
refresh button reads everything again (an episode folder added or removed by
hand shows then). For a runs folder in WSL, the `pnpm dev` page (open it
from Windows at the address it prints) is faster still: it reads the files on
the Linux side and needs no permission.

Every page has the same frame: the sidebar (the Runs/Docs switch, the page's
list, the open folder) and a header with the page's title and actions. The
viewer opens in the system's theme and remembers a choice made with the
theme button.

| Page   | Shows                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            |
| ------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Runs   | First, the experiment's own `description` (from its config) and its facts: when it ran, time running (the time at least one episode was running, so idle time between launches does not count), backend, topology, triggers, budget (per agent or shared), what it spent (as `nasma report`: unknown, or "at least", when a run has no cost) and the code revision. Then, when both vary, each treatment and each model on its own. Then every treatment and model pair, best first (recovery rate leaving out invalid runs, no-fault controls and prevented runs (fixed before anything broke), counting an episode that relapsed as not recovered, as `nasma report` does; then median time to recover among the runs that recovered), the single best in solid Ink, with cost, calls and messages per run and how many runs a budget stopped. Against them, one column per scenario, grouped by the org the fault is in and hardest first, headed by what broke and where (`Loss 70%`, `f2–f1`), generated from the faults as configured; two heads that read alike add what tells them apart. Each cell has one mark per run, in repeat order, and the median time or what ended the runs. The configuration stays pinned while the scenarios scroll sideways (with less room, only its name). Click a head (or a cell) to open that scenario: its description, faults, triggers, and a replay card per run; it stays open after a replay. |
| Docs   | The pages in `docs/`, in the order of `docs/nav.yml`. Search (Ctrl/⌘ K, then `#` for the docs alone) finds pages, sections and reference rows, typos forgiven, and marks the words where it lands. "Copy as Markdown" copies a page's source, to paste to an agent. No folder needed: open `#/docs`.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                             |
| Replay | The canvas (the service's state and the fault first, then the agents), the events column, and the timeline bar. The sidebar lists the scenario's other episodes, one click away.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                 |

On the replay, drag the canvas to pan, pinch or ⌘-scroll to zoom (a mouse wheel
steps a notch at a time), or use the zoom and fit buttons in its bottom-right
corner. Drag a device, an agent, or an org by its header (or its card, zoomed
out) to move it, and an org's left, right or bottom edge or its bottom-right
corner to give it more room; a frame never gets smaller than its devices need,
and agents keep their place among its devices as it moves or is resized. An
agent stays inside its org's frame, and one dropped on a device or another agent
moves off it. Layouts are remembered per topology, and "Reset layout" in the ⋯
menu undoes them (the menu also saves and loads them as files, see
[Figures](#figures)). Click a device, agent or link for its card. Each agent is a
robot with its org's marker. An org with a team is drawn as an org chart: the
network stays flat, and the team hangs under the org's chip in its header, a
row of tags per layer with each manager over the agents it manages (a team too
wide for its frame is listed under its manager instead); under each
device is the agent that operates it (selecting an agent rings its devices). A
thin line runs from each agent up to its manager, team messages travel along it
into an arrowhead on the receiver, and a tag gives its agent's state in words.
Zoomed out, the org's card says how many agents it has. An agent's
card names its manager, and lists the devices it operates and the ones it can
only read. When a monitor raises an alert, its tile (or, for a monitor with no tile, the
device the alert is about) shakes once and shows a bell. When an alert or a ticket reaches an agent and wakes it, a thick arrow runs
into that agent from where the work came from (the monitor, or the customer for a
ticket), with a bell or a ticket on it, and the agent is outlined, for about
twice as long as an action's wire shows. Devices, agents and
links also take the keyboard: Tab to one, Enter for its card. A fault an agent
repaired is drawn until the latest change an agent made to its devices before the
end-of-episode check found it gone, since no event says when it went; the event
list marks that end "Fault cleared, inferred". A fault no repair can clear (a
flapping link) stays on until the evaluator clears it. The list also shows where the
episode ended early ("Incident over") and each device whose configuration
differs at the end from before the fault ("Configuration changed", with the
diff in its details). › on an event
opens its details and raw data. The copy button next to an experiment or run
name copies its folder path (absolute under `pnpm dev`).
`#/x/<experiment>/e/<episode>?t=4.2` links to a moment and `?k=<event id>`
to an event. `<experiment>` is its folder under the opened one, with `/` written
`%2F` (`#/x/pilot%2Foracle-sim`); an older link by name still works
when only one experiment has that name. `#/x/<experiment>?scenario=<name>`
opens that scenario, even when a filter would hide it.

### Shortcuts

`?` shows every shortcut and gesture, and each control's tooltip shows its own. The replay
lists its main keys in the canvas's top-right corner, with a button for the sheet, where
the canvas is wide enough.

| Keys          | Does                                            |
| ------------- | ----------------------------------------------- |
| `?`           | the sheet of shortcuts                          |
| Ctrl/⌘ `B`    | fold or unfold the sidebar (or drag its edge)   |
| `Shift` `T`   | switch between light and dark                   |
| Ctrl/⌘ `K`    | search docs and runs                            |
| `/`           | filter the scenarios (Runs)                     |
| `Space`       | play or pause                                   |
| `←` `→`       | previous or next event                          |
| `[` `]`       | slower, faster                                  |
| `E`, `L`      | fold the events column, show or hide the legend |
| `0`, `+`, `−` | fit the network to the view, zoom in, zoom out  |
| `F`           | full screen: the canvas and timeline alone      |
| `Esc`         | close the open card or dialog                   |

Ctrl/⌘ K (or the search button at the foot of the sidebar, or on a phone in the page header) opens one search for the
docs, the runs (experiments, scenarios and episodes, with each episode's status, time to
recover and cost), the current page's kind first. A first `#` keeps it to the docs and
`@` to the runs; on a replay, `:` to that episode's events (all but the monitor's probes), and
a time after it (`:90`, `:1:30`) offers a jump there. Picking an event moves the replay to it
and selects it. Tab switches between them and Backspace in an empty box goes back to
everything. With nothing typed it shows recent picks. A result whose title, or a name it goes
by, is the query goes to the top.

An episode is found by its status (`failed`, `recovered`, `invalid`; as a filter also by the word its row shows, `status:not-recovered`) and by how it ran (its topology, backend, controller and trigger), and runs also take filters: `status:` `model:` `treatment:` `fault:` `org:` `exp:` `scenario:`
`kind:` (experiment, scenario or episode), and `-model:oracle` leaves those out. While one is
typed the list offers its values with their counts, by their start or a folder's (`model:haik`
is `haiku-5.5`; `exp:oracle-sim` is every experiment of that name, a whole folder path
just that one), else within a typo or two (a swap of two neighbouring letters is one: `model:haku`, `model:oracel`); Tab or Enter takes one, and a space after it makes it a chip (Backspace in an
empty box removes the last). Filters alone list everything that matches, so
`@status:failed model:haiku-5.5` lists those episodes.

↑ ↓ (or Ctrl N, Ctrl P) move, Enter opens, ⌘/Ctrl Enter opens in a new tab, Shift Enter
copies the link, Esc clears the box and then closes.

### Figures

"Save figure as SVG" in the replay's ⋯ menu saves the canvas at the current
moment, zoom and layout as a vector file on the page's background (switch to
the light theme first for a paper figure). It is close to the screen, not
identical: labels name Inter, which the file does not embed, so a machine
without Inter draws them in its own sans-serif, and a tile caught mid-shake is
saved at rest. It holds the
network, the agents and what is happening on them; the panes over the canvas
(the service's state, the legend, an open card) are not in it, so take a
screenshot when they belong in the figure. Every status has a mark or a word as
well as a color, and full screen shows the canvas and timeline alone.

"Save layout to file" saves the layout behind a figure, and "Load layout from
file…" loads one in any browser for the same topology (same name and devices),
so a published figure can be drawn again. A layout file keeps working after a
viewer update changes the automatic layout. For plots made elsewhere, see the
chart style in `.agents/skills/design/brand.md`.

## Publish

The built site is static, with hash routes, so any static host serves `dist/`
as it is. It holds the docs and no runs. It is published by hand to
nasma.abdomash.com, a Cloudflare Worker that serves only these files, with the
[`cf` CLI](https://developers.cloudflare.com/cf/) logged in to the account:

```sh
pnpm build
cf deploy dist      # the Worker's name and domain are in cloudflare.config.ts
```

Nothing publishes on push.

## Layout

| Path                   |                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |
| ---------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `src/data/`            | reading folders (`source.ts`), finding experiments (`index.ts`), the event parser (`parse.ts`) and its types                                                                                                                                                                                                                                                                                                                                                                                   |
| `src/app/`             | the frame: routes (`route.ts`), queries, the open folder, theme, sidebar and shortcuts                                                                                                                                                                                                                                                                                                                                                                                                         |
| `src/features/runs/`   | the runs page                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  |
| `src/features/docs/`   | the docs: pages and their order bundled from `../docs` (and `../docs/nav.yml`) at build time, rendered with marked and highlight.js; their search records (`records.ts`)                                                                                                                                                                                                                                                                                                                       |
| `src/features/search/` | the search engine on MiniSearch (one tokenizer for indexing, queries and highlights, re-ranking, snippets) and the Ctrl/⌘ K palette: its state and key (`store.ts`, `hotkey.ts`, loaded with the app), modes and groups (`model.ts`), the open episode's events (`episode.ts`), the filter grammar (`query.ts`), the runs index (`runs.ts`; `useRunsIndex.ts` builds it in the query cache, a chunk at a time, once per read of the folder), and `Palette.tsx`, loaded at idle or on first use |
| `src/index.css`        | the design tokens (checked by `src/tokens.test.ts`), the canvas's classes and the docs' prose styles                                                                                                                                                                                                                                                                                                                                                                                           |
| `src/features/replay/` | the replay: canvas, geometry, auto layout, playback, event list, timeline                                                                                                                                                                                                                                                                                                                                                                                                                      |
| `src/components/ui/`   | shadcn-style components on Base UI                                                                                                                                                                                                                                                                                                                                                                                                                                                             |

The parser reads the events documented in `docs/reference/events.md`; when an
event type changes there, update `src/data/parse.ts` and its test. The episodes
in `src/data/__fixtures__/fresh/` are recorded from the simulator by
`uv run python ../scripts/viewer_fixtures.py`. `src/data/fresh.test.ts` fails when
`parse.ts` reads a field they lack, and the Python tests fail when the runner
stops writing a field they hold: rerun the script, then fix `parse.ts`.

```sh
pnpm typecheck && pnpm lint && pnpm test   # also run by ../scripts/check
```

The tests also check the design rules (`src/tokens.test.ts`: every text and
background pair at 4.5:1 or more in both themes, borders and outlines, one
palette per meaning, only the five sizes, two weights and the corner scale)
and every link between docs pages (`src/features/docs/content.test.ts`). The search has a
relevance suite (`src/features/search/search.test.ts`), over the docs and the runs: each query,
typos included, must find its page or row in the top 3.

## Screenshots

|                                                          |                                                     |
| -------------------------------------------------------- | --------------------------------------------------- |
| ![Runs](docs/screenshots/runs.png)                       | ![An agent's card](docs/screenshots/agent-card.png) |
| ![An event's details](docs/screenshots/event-detail.png) | ![The docs](docs/screenshots/docs.png)              |
