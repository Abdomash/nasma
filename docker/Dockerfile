# The development and run environment for the Mininet backend: Mininet, Open vSwitch, FRR
# (BGP on routers; root joins frrvty so its daemons run as root), traffic tools, and NASMA's
# Python dependencies. Run it privileged (scripts/dev does).
# On kernels without the openvswitch module (WSL2, Docker Desktop) use datapath: user.
# It builds for amd64 and arm64: k6 is downloaded for the architecture the image is built on.
# Claude Code and Codex, for external agents, are pinned and installed outside HOME, since NASMA gives
# each agent process a home of its own (agents/external.py).
FROM node:24.12.0-bookworm-slim AS node
FROM ubuntu:24.04

ARG K6_VERSION=v2.4.0
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      mininet openvswitch-switch iproute2 iputils-ping iptables curl procps net-tools ethtool \
      arping traceroute iperf3 kmod python3 python3-venv ca-certificates git frr \
    && rm -rf /var/lib/apt/lists/* \
    && usermod -a -G frrvty root \
    && arch=$(dpkg --print-architecture) \
    && case "$arch" in amd64|arm64) ;; *) echo "no k6 release for $arch" >&2; exit 1 ;; esac \
    && curl -fsSL "https://github.com/grafana/k6/releases/download/${K6_VERSION}/k6-${K6_VERSION}-linux-${arch}.tar.gz" \
       | tar -xz -C /usr/local/bin --strip-components=1 "k6-${K6_VERSION}-linux-${arch}/k6" \
    && k6 version

ARG CLAUDE_CODE_VERSION=2.1.332
ARG CODEX_VERSION=0.172.0
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && npm install -g --no-fund --no-audit \
       @anthropic-ai/claude-code@${CLAUDE_CODE_VERSION} @openai/codex@${CODEX_VERSION} \
    && npm cache clean --force \
    && claude --version && codex --version

# Mininet comes from apt, so the environment sees system site packages.
COPY --from=ghcr.io/astral-sh/uv:0.11.28 /uv /usr/local/bin/uv
RUN python3 -m venv --system-site-packages /opt/venv
COPY pyproject.toml uv.lock /tmp/nasma/
RUN cd /tmp/nasma && uv export --frozen --no-dev --group test --all-extras --no-emit-project --no-hashes > requirements.txt \
    && uv pip install --python /opt/venv/bin/python --no-cache -r requirements.txt \
    && rm -rf /tmp/nasma
# An editable install pointing at /work/src, where the repository is mounted: this registers the
# package's entry points (plugins) while the code itself always comes from the mount.
COPY pyproject.toml README.md /work/
RUN mkdir -p /work/src/nasma && touch /work/src/nasma/__init__.py \
    && uv pip install --python /opt/venv/bin/python --no-cache --no-deps -e /work \
    && rm -rf /work/*

COPY docker/entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod +x /usr/local/bin/entrypoint.sh
ENV PATH=/opt/venv/bin:$PATH PYTHONDONTWRITEBYTECODE=1
WORKDIR /work
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["bash"]
