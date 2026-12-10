"""Where the testbed is and how to reach it, kept out of the repository.

Addresses and credentials live in a local file that git ignores (default
``settings.local.yaml`` at the repository root, section ``netfaultbed:``).
Experiments name the file, never the values. Secrets are references
(``env:NETFAULTBED_TOKEN``) resolved at run time. ``settings.local.yaml.example``
lists the keys.
"""

from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field

from ...runner.config import secret


class Ssh(BaseModel):
    model_config = ConfigDict(extra='forbid')
    user: str = Field(description='the SSH user on the machines, which needs passwordless sudo')
    jump: str | None = Field(default=None, description='user@host to jump through (ssh -J)')
    key: str | None = Field(default=None, description='private key file (default: the agent or ~/.ssh)')
    machines: dict[str, str] = Field(default_factory=dict, description='machine name -> address')


class Settings(BaseModel):
    model_config = ConfigDict(extra='forbid')
    orchestrator: str = Field(description="base URL of the testbed's own service")
    ca: str | None = Field(default=None, description="the testbed's CA certificate, for HTTPS")
    token: str = Field(default='env:NETFAULTBED_TOKEN', description='reference to the testbed token')
    user: str = 'nasma'
    onos: str = Field(description='ONOS REST base URL')
    onos_user: str = 'onos'
    onos_password: str = 'env:NETFAULTBED_ONOS_PASSWORD'
    app_id: str = 'org.nasma.agents'  # the ONOS application our flows are installed under
    physical_flow_table: int | None = Field(
        default=None,
        description='the OpenFlow table the physical switches accept rules in; unset lets ONOS use table 0',
    )
    topology: str | None = Field(default=None, description='testbed topology that must be active')
    activate: bool = Field(default=False, description='activate `topology` when another one is active')
    hold_s: float = Field(default=3600, description='how long a hold on the testbed lasts unless released')
    frr_dir: str | None = Field(
        default=None,
        description="where `lab up` keeps its routers' files, which must be /run/nasma-lab/frr; set it to offer BGP",
    )
    ssh: Ssh

    @classmethod
    def load(cls, path: str | None = None, overrides: dict[str, Any] | None = None) -> 'Settings':
        file = Path(path or 'settings.local.yaml')
        raw: dict[str, Any] = {}
        if file.exists():
            raw = dict((yaml.safe_load(file.read_text()) or {}).get('netfaultbed') or {})
        raw.update(overrides or {})
        if 'orchestrator' not in raw or 'onos' not in raw or 'user' not in (raw.get('ssh') or {}):
            raise ValueError(
                f'netfaultbed settings need orchestrator, onos and ssh.user (in {file} under netfaultbed:)'
            )
        return cls.model_validate(raw)

    def resolve(self, reference: str, required: bool = True) -> str:
        if reference.startswith('env:'):
            value = secret(reference)
            if not value and required:
                raise ValueError(f'{reference} is not set (environment or .env)')
            return value or ''
        return reference
