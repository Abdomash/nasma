---
name: review
description: How to review a NASMA diff cheaply and what is worth flagging. Use when asked to review a branch, a diff, or another agent's work.
---

# Reviewing a change

A review only reads, so it needs no checkout or worktree:

```sh
git diff main...<branch> > <scratchpad>/review.diff   # or: git diff --cached, git diff, for uncommitted work
git diff --stat main...<branch>
git show <branch>:<path>                              # a whole file as the branch has it
```

Write the diff to a file in your own scratchpad (a shared path like `/tmp/review.diff` is overwritten
when reviewers run in parallel) and read it from there. Then open only the files the diff needs for
context, several in one turn.

## Worth flagging

- Behaviour that's wrong for a real input: trace it, or run it (`scripts/check --fast`, one test file,
  or the app via the `e2e` skill). Report what you saw, not what might happen.
- Broken layering (`environment` ↔ `agents`, core → `integrations`), metrics computed from anything
  but events (`.agents/decisions.md`), and unrecorded agent actions.
- Main-thread work in the viewer that scales with the runs folder.
- A user-visible change missing from `viewer/README.md` or the docs, a hand-edited generated file
  (see `AGENTS.md`), or a design that departs from `brand.md` in the `design` skill.
- Code that's much longer than the problem needs.

Skip style the formatters and linters already enforce, and taste that the design rules don't back.
Rank findings by severity, and give each one a file, a line and a concrete failing case.
