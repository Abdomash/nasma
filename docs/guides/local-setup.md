# Local setup

NASMA runs in two places: on your machine (the simulator, tests, reports) and
in a privileged container (anything that builds a real network with Mininet).

NASMA runs on Linux and macOS. On Windows, work inside
[WSL2](https://learn.microsoft.com/windows/wsl/install): the runner uses POSIX
file locks and process groups, and the scripts are POSIX shell, so `nasma`
refuses to start on native Windows.

## On your machine

Requires Linux or macOS (on Windows, WSL2), Python 3.12+ and [uv](https://docs.astral.sh/uv/). The
viewer, which replays episodes, also needs Node.js 22.18+ or 24.11+ and
[pnpm](https://pnpm.io/installation) 10 (`corepack enable` gives the version
`viewer/package.json` names).

```sh
git clone https://github.com/Abdomash/nasma.git && cd nasma
uv sync --all-extras
cp .env.example .env        # then fill in a key if you will use real models
uv run nasma doctor --backend sim
uv run nasma run oracle-sim
```

`nasma doctor` on its own checks the Mininet backend, so outside the dev
container it reports "Not ready" with root, Mininet and Open vSwitch missing.
That is expected: `--backend sim` checks the simulator, and
`scripts/dev python -m nasma doctor` checks Mininet where it runs.

Model keys are read from the environment or from `.env`:

```dotenv
OPENAI_API_KEY=...
# any OpenAI-compatible endpoint; leave unset for OpenAI
OPENAI_BASE_URL=https://openrouter.ai/api/v1
# only for provider: anthropic
ANTHROPIC_API_KEY=...
```

`.env` is ignored by git. Configs refer to keys only by name (`env:...`).
Write values without quotes: Docker reads `.env` for the dev container and
keeps quotes as part of the value, so `scripts/dev` warns about a `.env` with
quoted values.

## The dev container

Mininet needs root, network namespaces and Open vSwitch. `scripts/dev` runs any
command in a privileged container that has them, with the repository mounted
at `/work` and your `.env` loaded. The image is built on first use and rebuilt
when the dependencies change.

```sh
scripts/dev python -m nasma doctor            # what the backend can do on this machine
scripts/dev python -m nasma run configs/experiments/oracle-mininet.yaml
```

Requirements: Docker that can run privileged containers (Docker Engine on
Linux, or Docker Desktop on Windows/WSL2 and macOS).

Only the repository is mounted, and the container is removed when the command
ends. So `--output` must point inside the repository, such as
`--output runs/trial`: a path like `/tmp/out` is written inside the container
and lost.

### Apple Silicon and other arm64 machines

The dev image builds for the machine's architecture, and installs the k6 build
for it. NASMA has been validated on amd64 Linux and WSL2, not on arm64 Macs.
ONOS is the one gap: `onosproject/onos:2.7.0` is published for amd64 only, so
on arm64 `scripts/onos start` runs it under Docker's amd64 emulation (Docker
Desktop provides it), which is slow. The scenarios that need ONOS (`control:
onos`) depend on that. Everything else, the simulator included, runs natively.

### Kernels and what they allow

`nasma doctor` reports what the machine supports. Two things vary:

- **The Open vSwitch kernel module.** Without it (WSL2, Docker Desktop), use the
  userspace datapath: `backend: {kind: mininet, options: {datapath: user}}`.
  The experiments in `configs/experiments/` already do.
- **`netem`.** Delay, jitter, loss, corruption and rate-limit faults need the
  kernel's `sch_netem` and `sch_tbf`. WSL2's 5.15 kernel lacks them, so there
  NASMA reports those scenarios as unsupported and skips them. WSL2's 6.18
  kernel has them, as does a native Ubuntu machine or a VM.

## ONOS

Scenarios that need a controller (`control: onos`) need a reachable ONOS 2.7.
For development, `scripts/onos` starts one in Docker and configures it:

```sh
scripts/onos start
NASMA_NETWORK=nasma scripts/dev python -m nasma run configs/experiments/oracle-mininet-onos.yaml
scripts/onos stop
```

The dev container reaches the controller by its container name, so experiments
use `control: {kind: onos, address: nasma-onos}`.

The configuration it applies is what any ONOS used with NASMA needs: the
OpenFlow, reactive forwarding, proxy ARP, host and LLDP discovery apps, and
`allowExtraneousRules`, so that faults and repairs made outside ONOS are not
deleted within seconds.

NASMA checks the OpenFlow and forwarding apps and `allowExtraneousRules` on
whichever ONOS it uses. `nasma doctor` fails its `onos` check when one is off,
and `nasma run` on Mininet stops with a setup error before it builds the
network or injects anything. To turn the setting on for your own ONOS:

```sh
curl -u onos:rocks -X POST -H 'Content-Type: application/json' \
  http://<onos>:8181/onos/v1/configuration/org.onosproject.net.flow.impl.FlowRuleManager \
  -d '{"allowExtraneousRules": "true"}'
```

## Parallel workers

A study's episodes can run side by side, each worker in its own dev container,
so with its own Mininet and Open vSwitch. Workers that use ONOS each need their
own controller too: every episode on a topology builds the same switches, and
one ONOS would mix them up.

```sh
scripts/parallel --onos 2 configs/experiments/oracle-mininet-onos.yaml   # starts two ONOS first
scripts/parallel 2 configs/experiments/oracle-mininet.yaml   # standalone switches: no ONOS needed
```

With `--onos`, `scripts/parallel` first runs `scripts/onos start 2`: one
controller per worker, `nasma-onos` on network `nasma` and `nasma-onos-2` on
`nasma-2`, each also answering to `nasma-onos` on its own network. So every
worker runs the experiment unchanged (`address: nasma-onos`) and reaches its
own. `scripts/parallel` then starts `nasma run --worker w<i>` once per worker; further arguments go to every worker, such as
`-s <scenario>` or `--output <dir>`. Each worker's lines start with its label.

`scripts/onos start` first removes every running `nasma-onos` container, so a
resume with `--onos` restarts all the controllers. To keep them, start them once
with `scripts/onos start 2` and run `scripts/parallel --onos-running 2 …`, which
joins the same networks and stops if a controller is missing. `scripts/onos
restart 2` recreates and configures only `nasma-onos-2`, for one that died.

All workers write to the same run directory, with one rule: a worker locks an
episode and runs it unless it is done. It first skips episodes another worker
holds, then waits for each of those, so it finishes whatever a worker that died
left behind; a study finishes as long as one worker is left. The lock is the
kernel's (`flock`), so it ends with its process however the process ends: no
timeouts, nothing to clean up. Ctrl-C stops every worker, each tearing its
network down first, and the same command resumes. The run directory must be on
a local disk, since network filesystems do not reliably share these locks.
To run an episode again, delete its directory; to run a whole experiment again,
give it another `--output`.

### Memory

On Windows, Docker Desktop runs in the same WSL2 VM as your shell, so the
`memory` line in `%UserProfile%\.wslconfig` is the ceiling for everything:
the controllers, the dev containers and the agents. Each worker uses about one
core and 2.7 GB of memory with its ONOS, plus its dev container. Measure with
`docker stats --no-stream` and `free -g` while the workers run, and pick the
number of workers that leaves several GB free. `NASMA_ONOS_MEMORY=4g
scripts/onos start N` caps each controller's memory. It is off by default,
because a cap can change the JVM's default heap. Docker keeps at most 50 MB of
each controller's console log.

### Parity: one worker against several

CPU contention can change timing-sensitive outcomes. Before a study relies on
several workers, run the same oracle and noop episodes with one worker and with
several, each into its own folder under `runs/` (a `/tmp` path is lost with the
container), then compare them:

```sh
scripts/onos start 8
NASMA_NETWORK=nasma scripts/dev python -m nasma run <experiment.yaml> -s <scenario> --output runs/pilot/parity-w1
scripts/parallel --onos-running 8 <experiment.yaml> -s <scenario> --output runs/pilot/parity-w8
uv run python scripts/parity.py runs/pilot/parity-w1 runs/pilot/parity-w8
```

Episode ids don't depend on the output folder or the worker, so the script
pairs the episodes by id. It passes when `valid` is the same in every pair and,
where both are valid, so are `recovered`, `control_passed`,
`detection.alerted_owner`, `detection.alerted_orgs` and whether service was
restored, the alert counts differ by at most 1, and
`timing.time_to_restore` differs by a median of at most 3 s and at most 10 s
in any pair. It also prints the median `load_end` on each side. If parity
fails, use fewer workers.

## Long runs

For a study that runs for hours or days:

- Run it from a tagged worktree, so every summary records one commit:
  `git tag study-v1`, `git worktree add ../nasma-study study-v1`, then
  `scripts/setup-worktree` there. It links `.env` and `runs/` from the main
  checkout but not `*.local.yaml` files, so copy the ones you need. Any edit to
  an experiment file changes its episode ids, so freeze the files too.
- Give experiments you will compare one seed, attempt count, budget and
  model list, so that matching episodes get the same workload seeds.
- Run it inside tmux, with one `--output` for every launch, such as
  `runs/study-v1`.
- `scripts/openrouter-key` reads the key in `.env`, asks OpenRouter for its
  credit limit, usage and what remains, and exits 1 under $15 (`--min 30` to
  change it) or when the key has no limit. Use a study key with a limit: a key
  that runs dry mid-launch fails every model call, so every episode it touches
  goes invalid.
- `scripts/study-queue 8 runs/study-v1 <a.yaml> <b.yaml> …` runs the files one
  after another with `scripts/parallel --onos-running 8`. It checks the key
  before each file, appends each file's console to
  `runs/study-v1/console-<file>.log` with `tee -ai`, and stops at the first
  failure. Rerunning the same command resumes, since finished episodes are
  skipped. `--dry-run` prints the commands.
- Don't run tests, the viewer's dev server or other heavy jobs on the same
  machine while it runs. They take cores and shift the timing that the parity
  check certified.

## Cleaning up

A killed run can leave bridges and interfaces behind; the next run refuses to
start until they are gone:

```sh
scripts/dev python -m nasma clean
```

It removes what the last Mininet network recorded: its bridges, its interfaces,
the processes the episode started (by the PID files in its working directory),
and that directory. Other `/tmp/nasma-*` files, such as the NetFaultBed undo
journal, stay.
