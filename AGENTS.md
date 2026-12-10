# Working in NASMA

NASMA (Network Assurance Sandbox for Multi-Agents) breaks an emulated network that several
organizations operate, hands the problem to their agents, and measures whether and how fast service
comes back. `README.md` covers what it does and how to run it; `docs/` explains the design. Read
those instead of guessing. The person's instructions come first: everything here is a default.

- `src/nasma/` is the Python package; `viewer/` is the React app that reads the docs and replays runs
  (`viewer/README.md`). `environment` and `agents` never import each other, and `lint-imports`
  enforces that (see `docs/concepts/architecture.md`).
- The name is **NASMA** in prose and `nasma` for the command, package and logo
  (`.agents/skills/design/brand.md`, "The name").
- `.agents/decisions.md` says what the code keeps on purpose and why. Check it before changing what it
  covers, and update it when a reason changes.

## Checks

`scripts/check` is the gate (CI runs the same script on pull requests). Use `scripts/check --fast` while you iterate: it
checks only what the branch changed. Run `scripts/check` once before committing; the Python tests,
which run whole episodes in real time, set its length. Read a failure before rerunning. A failing
step skips the rest of its group, so after the fix, rerun that group's steps or `--fast`. The
`check` skill says what each step catches and how to rerun it.

## Generated files

Don't hand-edit these. Change the source and regenerate:

- `docs/reference/{cli,configuration,events,operations-and-faults}.md` come from the code, via
  `uv run python scripts/reference.py`. The tests fail if they are stale.
- `configs/teams/campus-*.yaml` and `configs/monitoring/campus-*-noc.yaml` come from
  `uv run python scripts/campus_configs.py`. The tests fail if they are stale.
- `uv.lock` and `viewer/pnpm-lock.yaml` come from `uv add` and `pnpm add`.
- `viewer/src/data/parse.ts` follows `docs/reference/events.md`. When an event changes, update it and its test.
- `viewer/public/demo/` comes from `uv run python scripts/viewer_demo.py`, which copies the demo episodes
  from `runs/`.
- `viewer/src/data/__fixtures__/fresh/` comes from `uv run python scripts/viewer_fixtures.py`. The tests fail
  when the runner stops writing a field it holds: rerun the script, then make `fresh.test.ts` pass.

## Worktrees and scratch files

Work in the current checkout. Make a git worktree only when several agents change code at the same
time. After making one, run `scripts/setup-worktree`, which installs what's missing and links `.env`
and `runs/` from the main checkout. To continue a branch that already has a worktree, use that
worktree. Agents that only read don't need one: `git diff main...<branch>` and
`git show <branch>:<path>` show any branch.

Keep scratch files (notes, benchmarks, screenshots) outside the repository, in your scratchpad or a
temp directory, so they can't be committed.

## Habits that save time

- Before writing a helper or looking for a tool, use the repository's skills that fit the task. If
  none covers it, add what you need as a pinned dev dependency (`uv add --dev`, `pnpm add -D`)
  instead of searching the machine for a copy. Search inside the repository, not the whole machine.
- Batch independent reads, searches and commands into one turn. Most of an agent's time is spent
  between tool calls, not inside them.
- Give long commands a timeout, and wait on a process instead of polling with `sleep`.
- `runs/` can grow large. Benchmark against one experiment folder, not the whole tree.

## Hazards

- `scripts/onos start` and `stop` remove every `nasma-onos` container on the machine, including
  ones another agent is using. Check `docker ps` first, and reuse a running controller.
- A worktree's `runs/` and `.env` are links to the main checkout's: deleting or editing what's in
  them there changes the real results and keys. Send trial runs elsewhere with `--output`.

## Commits

Use conventional commits with a scope from the area, such as `feat(viewer): …`, `fix(runner): …` or
`docs: …`, as in `git log`.

## Skills

`.agents/skills/` (also `.claude/skills/`) holds the how-to for each kind of work. When one fits the
task, use it. When you catch yourself rediscovering something (a slow command, a setup step, how to
see a result), add a script or a few lines to the right skill, in the same style: the cost and when
to use it, no numbers that drift. Fix what's stale in the same change.
