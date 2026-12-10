"""The integration's command line.

python -m nasma.integrations.netfaultbed import-topology TOPOLOGY.yaml INVENTORY.yaml -o OUT.local.yaml
python -m nasma.integrations.netfaultbed lab up|check TOPOLOGY      # routers and their hosts (lab.py)
python -m nasma.integrations.netfaultbed lab down
python -m nasma.integrations.netfaultbed lab bgp-block on|off TOPOLOGY SWITCH PREFIX
"""

import argparse
import asyncio
from pathlib import Path

import yaml

from ...environment.topology import find, from_dict, load
from .topology import convert


def main() -> int:
    parser = argparse.ArgumentParser(prog='python -m nasma.integrations.netfaultbed')
    sub = parser.add_subparsers(dest='command', required=True)
    imp = sub.add_parser('import-topology', help='turn a testbed topology and inventory into a NASMA topology')
    imp.add_argument('topology', type=Path)
    imp.add_argument('inventory', type=Path)
    imp.add_argument('-o', '--output', type=Path, required=True, help='write here (use a *.local.yaml name)')
    imp.add_argument('--customer', help='host to treat as the customer (default: the first user host)')
    imp.add_argument('--service', default='application server', help='label prefix of the service host')
    imp.add_argument('--twin', action='store_true', help='without testbed references: a twin to run on Mininet')
    lab = sub.add_parser('lab', help="build, check or remove a topology's routers and their hosts on the testbed")
    lab.add_argument('--settings', default='settings.local.yaml', help='the settings file (netfaultbed: section)')
    actions = lab.add_subparsers(dest='action', required=True)
    for name, text in (('up', 'build them'), ('check', 'namespaces, BGP and HTTP from the customer to the service')):
        actions.add_parser(name, help=text).add_argument('topology', help='a name in configs/topologies, or a path')
    actions.add_parser('down', help="remove what lab up made, from each machine's state file (safe to repeat)")
    block = actions.add_parser('bgp-block', help='drop BGP toward PREFIX on SWITCH through ONOS, or remove that drop')
    block.add_argument('state', choices=['on', 'off'])
    block.add_argument('topology')
    block.add_argument('switch')
    block.add_argument('prefix', help='the peering network, such as 192.0.2.0/24')
    args = parser.parse_args()
    if args.command == 'lab':
        return _lab(args)
    raw = convert(
        yaml.safe_load(args.topology.read_text()),
        yaml.safe_load(args.inventory.read_text()),
        customer=args.customer,
        service=args.service,
        twin=args.twin,
    )
    topology = from_dict(raw)  # validates
    header = (
        '# A twin of a testbed topology: the same network without testbed references, for Mininet.\n'
        if args.twin
        else '# Imported from a testbed. Contains its addresses: do not commit.\n'
    )
    args.output.write_text(header + yaml.safe_dump(raw, sort_keys=False))
    print(
        f'{args.output}: {len(topology.switches)} switches, {len(topology.hosts)} hosts, '
        f'organizations {", ".join(topology.operating_orgs())}'
    )
    return 0


def _lab(args: argparse.Namespace) -> int:
    from .lab import Lab

    topology = load(find(args.topology, [Path('configs/topologies')])) if 'topology' in args else None
    lab = Lab(topology, settings=args.settings)
    if args.action == 'up':
        print(asyncio.run(lab.up()))
    elif args.action == 'down':
        print(asyncio.run(lab.down()))
    elif args.action == 'bgp-block':
        print(asyncio.run(lab.bgp_block(args.state == 'on', args.switch, args.prefix)))
    else:
        rows = asyncio.run(lab.check())
        for what, ok, detail in rows:
            print(f'{"ok" if ok else "FAILED":7} {what:8} {detail}')
        return 0 if all(ok for _, ok, _ in rows) else 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
