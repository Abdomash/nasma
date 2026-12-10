---
name: workflow
description: How to split NASMA work across several agents - stages, how much reasoning each needs, how they hand off, and what each agent's prompt must say. Use before spawning subagents or writing a multi-agent workflow.
---

# Multi-agent work

Most work needs one agent. Split work only when the parts are truly independent, or when a lighter
agent can gather facts for one doing the hard reasoning. Each agent has to learn the repo and the
task again, so give each a whole job and keep related steps together. Most of a multi-agent run's
time goes to the turns between tool calls, not to the tools or checks: use fewer turns and agents.

## Stages and reasoning

- **Light reasoning** (a faster model or lower effort): mapping code, gathering facts,
  confirm-or-refute checks, small reviews.
- **The most capable setting**: building, judging between designs, the final review of a large or
  risky change.
- **Review once.** Use a cheap check after each phase (`scripts/check --fast`, plus a quick read of
  the phase's diff), then one careful review at the end. A reviewer-fixer after every phase plus a
  final panel does the same work twice.
- **Fold small phases together.** A phase that takes a few minutes belongs with its neighbour.
- **Parallel only on disjoint files.** Agents changing the same files at once collide. Give parallel
  builders separate worktrees (`scripts/setup-worktree`), or run them one after another in one
  checkout.

## Handoffs

- Write shared context (the design, the user's decisions) to one file in the scratchpad and pass the
  path. Don't paste it into every prompt.
- Each builder finishes by writing a short handoff: files touched, decisions taken, what's left and
  what's risky. The next agent reads that instead of rediscovering everything.
- Tell each reviewer which part of the diff is theirs (the `review` skill says how to read it).

## What each prompt needs

Every agent reads `AGENTS.md`, so its habits (batching, timeouts, checks, scratch files) already
apply. A prompt adds what the agent can't know: its task and which files are its, the worktree to
work in, the path of the shared-context file, and the handoff to write. If an agent's tool doesn't
load `AGENTS.md`, tell it to read that file first.
