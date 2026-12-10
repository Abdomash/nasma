---
name: e2e
description: Run NASMA for real and look at it. Drive the viewer in a headless browser (Playwright - screenshots, clicks, keyboard, measuring main-thread blocking, any page automation) with scripts/drive; run experiments on the simulator, in Mininet or with ONOS; and inspect what a runs folder holds. Use to see a change working beyond unit tests.
---

# Running it for real

## The viewer, in a browser

`scripts/drive` opens the viewer in headless Chromium and runs any Playwright code you give it. Use
it for screenshots and for anything you would otherwise do by hand in a browser, instead of writing
a one-off Playwright script. Its header lists the arguments and the helpers in scope.

```sh
scripts/drive '#/docs' --shot docs.png                     # light theme, 1440x900
scripts/drive '#/docs' --shot docs-phone.png --dark --size 390x844
scripts/drive '#/x/oracle-sim' <<'JS'
await page.keyboard.press('ControlOrMeta+k')
await page.keyboard.type('fault')
log(await longTasks(() => page.keyboard.press('Enter')))  // blocking it caused, in ms
await shot('after.png')
JS
```

- The first call starts this checkout's own dev server on a free port, and later calls reuse it
  (so later calls are quick). `scripts/drive --stop` stops it, and `VIEWER_URL=...` points drive
  at a server you started yourself. A worktree gets its own server, so it never shows another
  checkout's code.
- The dev server opens the repository's `runs/` read-only. To load or time against less data, start
  it with one experiment: `scripts/drive --stop`, then `NASMA_RUNS=../runs/<experiment> scripts/drive …`.
- Chromium is installed on first use. Playwright is a dev dependency of the viewer, so the lockfile
  sets its version.
- Page and console errors are printed at the end, and an exception in your code exits with status 1.
- A harness with its own browser tools can use those instead.
- The dev server reads `runs/` over HTTP, which is much faster than a folder Windows Chrome opens
  from WSL (`\\wsl.localhost`): there Chrome makes each file call one at a time, at several ms per
  small file and per entry listed, while 14 MB reads in tens of ms. To judge load speed on that path,
  count the files a page reads and the entries it lists (the `/__runs` requests show both) rather
  than timing the dev server.

Check both themes, and phone width for layout work. The screenshots in `viewer/docs/screenshots/`
are retaken by hand, in the light theme, when the interface changes visibly.

## What a runs folder holds

`uv run nasma report <dir>` tabulates recovery, timing and cost for every experiment under a folder,
however deeply nested, and `--by` regroups it (`--by model`). The file formats are in
`docs/reference/events.md` (events) and `docs/reference/configuration.md` (experiments), both
generated from the code.

## Simulator runs

`uv run nasma run oracle-sim` runs every scenario on the in-memory simulator with the scripted
oracle: no root, no model, several minutes (most of them in the `fabric-link-flap-alert`
episodes, which run to their 60 s deadline). To make a small run for the viewer, use `-s <scenario>`
and `--output <dir>` (`uv run nasma run --help`). Runs resume, so rerunning skips finished episodes.

## Mininet and ONOS

Anything that builds a real network runs in the privileged dev container:
`scripts/dev python -m nasma run oracle-mininet`. The image rebuilds only when the dependencies change.
Call `python` or `pytest` there directly, not `uv run`: uv in the container rebuilds the mounted
`.venv` for its own Python and leaves it owned by root, which breaks `uv run` on the host until you
delete it (`scripts/dev rm -rf /work/.venv`, then `uv sync --all-extras`).
The container mounts only the repository and `runs/` (in a worktree, the main checkout's), so give a
trial run a new folder there, `--output runs/<name>`: a `/tmp` path is lost with the container, and
other paths come back owned by root.

ONOS is slow to start and needs a few GB of memory, so start it once with `scripts/onos start` and
reuse it across runs (`NASMA_NETWORK=nasma …`). `start` replaces every running controller, so don't
call it before every run, and check `docker ps` for another agent's first. With several workers,
`scripts/parallel --onos-running N` reuses running controllers, and `scripts/onos restart I`
replaces one. Run `scripts/onos stop` when you're done. Before trusting several workers, compare a
one-worker run with `scripts/parity.py`. Long studies go through `scripts/study-queue`.
`docs/guides/local-setup.md` ("Parallel workers", "Long runs") has the procedure and thresholds.
`docs/guides/local-setup.md` explains what each kind of kernel supports (netem, the Open vSwitch module).

## Claude Code and Codex cells

The dev image has the pinned CLIs (`scripts/dev sh -c 'claude --version; codex --version'`), so CLI
cells run there like any other: `configs/experiments/study-harness-*.yaml`. To check a command's flags
and environment for free, copy one of those files to a `*.local.yaml` (git-ignored), point the base
URLs at `http://127.0.0.1:9`, replace the key references with literals and set the sim backend: each
CLI starts, reaches NASMA's MCP server and retries the closed port until the deadline, and its
`agent.turn` shows what NASMA read from it. Claude Code's first `system` line lists the MCP servers and
tools it sees.

A smoke copy of a study file (`repeats: 1`, a `*.local.yaml`) should keep the study file's `name:`.
Without it the experiment is named after the copy's file, and its results land in a folder of that
name instead of the study file's.
