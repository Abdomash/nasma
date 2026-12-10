---
name: check
description: Which of NASMA's checks to run when, what each catches, and how to read a failure. Use before running tests, lint or type checks, or before committing.
---

# Checks

`scripts/check` runs everything a change must pass. It has three modes:

| Command | When | Cost |
|---|---|---|
| `scripts/check --fast` | while iterating | only what changed, so seconds for a viewer change; every Python test once Python changed |
| `scripts/check` | once, before committing | set by the Python tests, which run whole episodes in real time |
| `scripts/check --mininet` | when a change touches a backend, faults or workloads that Mininet runs | much longer, needs Docker |

The groups run at the same time: a passing one prints its last line, a failing one its whole output.

`--fast` compares the branch with `main`, uncommitted and untracked files included. It runs the
Python checks if `src/`, `tests/`, `scripts/`, `configs/`, `docs/`, `.agents/`, README, CONTRIBUTING,
AGENTS or the dependencies changed, and the viewer checks if `viewer/` or `docs/` did, with only the
vitest files that import a changed module.

## What each step catches

- **ruff format / ruff check**: style and lint. To fix: `uv run ruff format src tests scripts`.
- **pyright** (errors only, `src/`): type errors (`uv run pyright -p . --level error src`).
- **lint-imports**: the layering contracts in `pyproject.toml`, such as `environment` and `agents`
  never importing each other and the core never importing `integrations`. A broken contract is a
  design problem, so don't silence it. Read `docs/concepts/architecture.md`.
- **pytest -n auto**: unit and conformance tests on the simulator. The slow ones run whole episodes
  in real time, which is why they're spread across cores. Run one file directly while you work on it:
  `uv run pytest -q tests/unit/test_x.py`. `test_docs.py` fails when `docs/reference/` is stale, so
  regenerate with `uv run python scripts/reference.py`.
- **viewer: typecheck, lint, vitest** (in `viewer/`): `src/tokens.test.ts` checks the design rules (contrast, the
  palettes, sizes, weights, corners), and `src/features/docs/content.test.ts` checks every link
  between docs pages.

`pnpm build` isn't part of the check. Typecheck already catches type errors, so build only when the
bundle itself matters, such as chunk sizes or lazy loading.

`check` runs `scripts/setup-worktree` first, which installs only what's missing, so don't reinstall.
