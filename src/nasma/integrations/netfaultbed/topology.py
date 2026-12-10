"""Import a testbed topology (its topology file plus its inventory, with domains, templates and pods) as a
NASMA topology.

Each domain becomes an organization. Nodes keep the testbed's names, and every
node's ``ref`` says where it runs on the testbed. User and IoT hosts are customer
premises (no organization). The output contains the testbed's addresses and ids,
so it belongs in a file git ignores (``configs/topologies/*.local.yaml``)::

    python -m nasma.integrations.netfaultbed import-topology TOPOLOGY.yaml INVENTORY.yaml \\
        -o configs/topologies/netfaultbed-NAME.local.yaml

With ``--twin`` the output is the same network without any testbed reference,
safe to commit, to run on Mininet. ``live_differences`` checks a running testbed
against a topology.
"""

from collections.abc import Collection
from typing import Any

from ...environment.topology import Topology


def convert(
    topology: dict[str, Any],
    inventory: dict[str, Any],
    *,
    customer: str | None = None,
    service: str = 'application server',
    twin: bool = False,
) -> dict[str, Any]:
    domains = topology.get('domains') or {}
    orgs = {d: {'description': f'the {info.get("label", d)} domain of the testbed'} for d, info in domains.items()}
    switches: dict[str, Any] = {}
    hosts: dict[str, Any] = {}
    links: list[list[Any]] = []
    phys = {s['name']: s for s in inventory.get('switches', [])}
    for name, info in (topology.get('physical') or {}).get('switches', {}).items():
        dpid = str(phys.get(name, {}).get('dpid', '')).removeprefix('of:')
        switches[name] = {
            'org': info.get('domain'),
            'role': info.get('role', 'switch'),
            'label': info.get('label', ''),
            'dpid': dpid,
            'ref': name,
        }
        orgs.setdefault(info.get('domain'), {'description': f'the {info.get("domain")} domain of the testbed'})
    for a, b in (inventory.get('links') or {}).get('data', []):
        if a.split(':')[0] in switches and b.split(':')[0] in switches:
            links.append([a, b])
    nodes = {n['pod']: n for n in inventory.get('nodes', [])}
    first_user = None
    service_host = None
    for pod, spec in sorted((topology.get('pods') or {}).items(), key=lambda kv: int(kv[0])):
        pod = int(pod)
        node = nodes.get(pod)
        if node is None:
            continue
        template = topology['templates'][spec['template']]
        domain = spec.get('domain')
        orgs.setdefault(domain, {'description': f'the {domain} domain of the testbed'})
        for i, sw in sorted(template.get('switches', {}).items(), key=lambda kv: int(kv[0])):
            name = f's{pod}{i}'
            if name in switches:  # pod 1 switch 11 and pod 11 switch 1 would share the name and the dpid
                raise ValueError(f'pod {pod} switch {i} would be named {name}, which is taken by another switch')
            switches[name] = {
                'org': domain,
                'role': sw.get('role', 'switch'),
                'label': f'{spec.get("label", "")}: {sw.get("label", "")}'.strip(': '),
                'dpid': f'{pod}{i}'.zfill(16),
                'ref': f'{node["name"]}:{name}',
            }
        for link in template.get('links', []):
            shaping = {k: link[k] for k in ('rate_mbit', 'delay_ms') if k in link}
            links.append([f's{pod}{link["a"]}', f's{pod}{link["b"]}', *([shaping] if shaping else [])])
        host_link = {k: v for k, v in (template.get('host_link') or {}).items() if k in ('rate_mbit', 'delay_ms')}
        for h in template.get('hosts', []):
            name, kind = f'h{pod}_{h["k"]}', h.get('kind', 'server')
            label = h.get('label', '')
            hosts[name] = {
                'org': None if kind in ('user', 'iot') else domain,
                'ip': f'172.16.{pod}.{h["k"]}',
                'mac': f'00:00:00:00:{pod:02x}:{int(h["k"]):02x}',
                'role': kind,
                'label': label,
                'ref': f'{node["name"]}:h{pod}_{h["k"]}',
            }
            links.append([name, f's{pod}{h["sw"]}', *([host_link] if host_link and kind in ('user', 'iot') else [])])
            if kind == 'user' and first_user is None:
                first_user = name
            if service_host is None and label.lower().startswith(service.lower()):
                service_host = name
        uplink = node.get('data_port') or {}
        if uplink.get('switch') in switches:
            links.append([f's{pod}1', f'{uplink["switch"]}:{uplink["port"]}'])
    customer_host = customer or first_user
    for name, h in hosts.items():
        if h['org'] is None and name != customer_host:
            h['role'] = 'customer' if h['role'] == 'user' else h['role']
    if twin:
        for node in [*switches.values(), *hosts.values()]:
            node.pop('ref', None)
        for name in (topology.get('physical') or {}).get('switches', {}):
            switches[name].pop('dpid', None)
    name = topology.get('name', 'imported')
    return {
        'name': f'netfaultbed-twin-{name}' if twin else f'netfaultbed-{name}',
        'description': (
            f'The testbed topology {name}, to run on Mininet: a twin of the hardware.'
            if twin
            else f'Imported from the testbed topology {name}.'
        ),
        'subnet': '172.16.0.0/16',
        'customer': customer_host,
        'service': service_host,
        'orgs': {k: v for k, v in orgs.items() if k},
        'switches': switches,
        'hosts': hosts,
        'links': links,
    }


def live_differences(
    topology: Topology,
    connected: set[str],
    bridges: dict[str, set[str]],
    links: Collection[tuple[str, int, str, int]] = (),
) -> list[str]:
    """How a running testbed differs from *topology*.

    *connected* holds the ONOS device ids that are available, *bridges* the Open
    vSwitch bridges found on each machine, *links* the links ONOS sees, as
    (device, port, device, port). A link between two switches of the topology must
    be one of them, in either direction, so a wrong port number is found at setup.
    No links at all means ONOS discovers none, and they are not checked.
    """
    problems = []
    for name, switch in topology.switches.items():
        if switch.device_id not in connected:
            problems.append(f'{name} ({switch.device_id}) is not connected to ONOS')
        machine, _, there = switch.ref.partition(':')
        if there and there not in bridges.get(machine, set()):
            problems.append(f'{name} is not running on {machine}')
    switches = topology.switches
    for link in topology.links if links else []:
        if link.a.node in switches and link.b.node in switches:
            a = (switches[link.a.node].device_id, link.a.port)
            b = (switches[link.b.node].device_id, link.b.port)
            if (*a, *b) not in links and (*b, *a) not in links:
                problems.append(f'{link.a} - {link.b} is not a link ONOS sees')
    return problems
