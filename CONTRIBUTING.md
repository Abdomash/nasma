# Contributing to NASMA

Thanks for helping. This page says how to set up, what a change must pass, and
how to send it.

## Set up

Follow [local setup](docs/guides/local-setup.md): Python 3.12+ and uv for the
package, and Node.js 22.18+ or 24.11+ with pnpm for the viewer and the full check. Anything
that builds a real network runs in the dev container (`scripts/dev`), which
needs Docker. `scripts/setup-worktree` makes a fresh clone or worktree runnable.

Read [the docs' home page](docs/index.md) and
[the architecture](docs/concepts/architecture.md) first. `environment` and
`agents` never import each other, and `lint-imports` enforces it.
[`.agents/decisions.md`](.agents/decisions.md) says what the code keeps on
purpose and why. Check it before changing what it covers.

## Check

`scripts/check` is the gate, and CI runs it on every pull request. Run it before you push. It runs
format, lint, types, the import contracts, the Python tests on the simulator
and the viewer's checks, which include every link in the docs.
`scripts/check --fast` checks only what your branch changed, for iterating.
`uv run pytest -n auto` runs the Python tests alone. A change to a backend, a
fault kind or a workload that Mininet runs should also pass
`scripts/check --mininet`, in the dev container.

Some files are generated. Change their source and regenerate them:

- `docs/reference/*.md` come from the code: `uv run python scripts/reference.py`.
- `configs/teams/campus-*.yaml` and `configs/monitoring/campus-*-noc.yaml` come
  from `uv run python scripts/campus_configs.py`.
- `viewer/src/data/__fixtures__/fresh/` comes from `uv run python scripts/viewer_fixtures.py`.
- `viewer/public/demo/` comes from `uv run python scripts/viewer_demo.py`.
- `uv.lock` and `viewer/pnpm-lock.yaml` come from `uv add` and `pnpm add`.

`viewer/src/data/parse.ts` follows `docs/reference/events.md`: when an event
changes, update it and its test.

## Run the study

The paper's study is the `study-*`, `scale-*`, `scale2-*`, `check-*`,
`check2-*` and `l3-twin.yaml` files in `configs/experiments/`, run with
`--output runs/study-v1`. They share one seed, so a ticket file and its monitor
file, a baseline and its main file, and a misleading ticket and its standard one
get the same workload seeds. Keep the seed, and the budget and attempt count
that paired files share, identical when you edit one of them, so the
comparisons stay fair. [Long runs](docs/guides/local-setup.md#long-runs)
says how to run them.

## Send a change

- Open an issue first for anything larger than a fix, so the design can be
  agreed before the code. The templates ask for steps to reproduce and a
  "Done when" list.
- Write commits as conventional commits with a scope from the area, such as
  `fix(runner): …`, `feat(viewer): …` or `docs: …`.
- Add a test for what you fix or add, and update the docs the change touches.
- Say in the pull request what you could not run for real, such as Mininet,
  ONOS or a real model.
