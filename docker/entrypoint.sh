#!/bin/sh
# Start Open vSwitch inside the container, run the command, then hand run outputs back to
# the host user (the container runs as root; scripts/dev passes HOST_UID and HOST_GID).
set -e
mkdir -p /var/run/openvswitch /etc/openvswitch /var/log/openvswitch
[ -f /etc/openvswitch/conf.db ] || \
  ovsdb-tool create /etc/openvswitch/conf.db /usr/share/openvswitch/vswitch.ovsschema
ovsdb-server --remote=punix:/var/run/openvswitch/db.sock --pidfile --detach \
  --log-file=/var/log/openvswitch/ovsdb-server.log 2>/dev/null
ovs-vsctl --no-wait init
ovs-vswitchd --pidfile --detach --log-file=/var/log/openvswitch/ovs-vswitchd.log 2>/dev/null
give_back() {
  # runs/, the trailing slash following a worktree's link to the main checkout's
  if [ -n "${HOST_UID:-}" ] && [ -d /work/runs/ ]; then
    chown -R "$HOST_UID:${HOST_GID:-$HOST_UID}" /work/runs/ 2>/dev/null || true
  fi
}
trap give_back EXIT
# scripts/dev runs this under tini (--init), which passes INT and TERM to the whole process group: the
# command handles them (nasma tears its network down) while this script waits to hand outputs back.
trap : INT TERM
set +e
"$@"
