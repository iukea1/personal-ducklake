"""Dagster code locations: one gRPC code server each (deploy/compose.locations.yaml, deploy/workspace.yaml).

    Location(name, module, port, mem_env, mem_default, extra_mounts, group_add)
    locations()      [Location], by port: every registered data domain (lakekit.registry) plus `platform`
    PLATFORM         the shared location (maintenance, catalog backup, size guard): docker.sock + ssh to ci-runners

A domain's location is derived from its registry entry: module `<package>.orchestration` (the package that defines
the Domain), mem env `<NAME>_MEM_LIMIT` (default 4g), the next free port from 4000. PINNED keeps today's live values
where they differ from that rule (markets' module and memory, the ports): a location's name and port are live
(Dagster keys schedules and run history by location name), so a new domain only ever adds a location.

Pure Python: importing this module needs neither dagster nor a domain package (lakekit.registry.specs() reads entry
points only). Generated files come from lake_dagster.manifest; tests/deploy checks they are current.
"""
from dataclasses import dataclass

from lakekit import registry

PORT_BASE = 4000
MEM_DEFAULT = '4g'


@dataclass(frozen=True)
class Location:
    name: str                   # Dagster location name (live: schedules and runs are keyed by it)
    module: str                 # `dagster api grpc --module-name`
    port: int
    mem_env: str                # deploy/.env variable capping each run container's memory
    mem_default: str
    extra_mounts: tuple = ()    # run-container volumes beyond data/ and .env (host:container[:mode], ${VAR} ok)
    group_add: tuple = ()       # extra groups of the run containers (e.g. the docker group for docker.sock)

    @property
    def service(self):
        """Compose service name of the code server (also its host name on the lake-orch network)."""
        return f'{self.name}-code'


# + docker.sock (prune_run_containers, image prune) with the docker group, and the ssh files for `ssh ci-runners`
# (du, SeaweedFS vacuum). Key, known_hosts and config are read-only.
PLATFORM = Location(
    name='platform', module='stock_lake.orchestration.platform', port=4001,
    mem_env='PLATFORM_MEM_LIMIT', mem_default='12g',
    extra_mounts=('/var/run/docker.sock:/var/run/docker.sock',
                  '${SSH_DIR:-/home/you/.ssh}/ci-runners_ed25519:/home/app/.ssh/ci-runners_ed25519:ro',
                  '${SSH_DIR:-/home/you/.ssh}/known_hosts:/home/app/.ssh/known_hosts:ro',
                  '${LAKE_REPO}/deploy/ssh_config:/home/app/.ssh/config:ro'),
    group_add=('${DOCKER_GID:-988}',),
)

# Live values that differ from the derivation rule (or must never move): {domain: {field: value}}.
PINNED = {
    'markets': {'module': 'stock_lake.orchestration.markets', 'port': 4000, 'mem_default': '24g'},
    'web': {'port': 4002},
}


def domain_location(name, spec, port):
    """Location of a registered domain `name` whose registry spec is 'module:attr'."""
    package = spec.partition(':')[0].strip().split('.')[0]
    kw = dict(name=name, module=f'{package}.orchestration', port=port, mem_env=f'{name.upper()}_MEM_LIMIT',
              mem_default=MEM_DEFAULT)
    kw.update(PINNED.get(name, {}))
    return Location(**kw)


def locations(specs=None):
    """Every code location, sorted by port: PLATFORM plus one per registered domain (specs: {name: 'module:attr'},
    default lakekit.registry.specs())."""
    specs = registry.specs() if specs is None else specs
    used = {PLATFORM.port} | {PINNED[n]['port'] for n in specs if 'port' in PINNED.get(n, {})}
    out = [PLATFORM]
    for name, spec in specs.items():
        port = PINNED.get(name, {}).get('port')
        if port is None:
            port = next(p for p in range(PORT_BASE, PORT_BASE + 1000) if p not in used)
            used.add(port)
        out.append(domain_location(name, spec, port))
    names = [loc.name for loc in out]
    if len(set(names)) != len(names):
        raise ValueError(f'duplicate location names: {names}')
    return sorted(out, key=lambda loc: loc.port)
