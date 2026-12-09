"""Resolve local tenant runtime configuration shared by the API and launcher."""

from pathlib import Path
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, RootModel

from .agent_runtime.gateway_client import _loopback_origin


class InsuranceProfile(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)

    runtime_id: str = Field(min_length=1)
    directory: Path
    gateway_url: str
    key_env: str = Field(min_length=1)

    @property
    def home(self):
        return self.directory / 'hermes-home'

    def gateway_key(self, env):
        key = env.get(self.key_env, '')
        if not key or any(not 33 <= ord(char) <= 126 for char in key):
            raise ValueError(f'Missing or invalid Gateway key in {self.key_env}')
        return key


def load_profiles(path, *, legacy_directory=None, legacy_gateway_url=None):
    config = Path(path).expanduser().resolve(strict=True)
    profiles = RootModel[dict[str, InsuranceProfile]].model_validate_json(config.read_bytes()).root
    occupied = [Path(legacy_directory).expanduser().resolve()] if legacy_directory else []
    ports, runtime_ids = set(), set()
    if legacy_directory:
        legacy = urlsplit(_loopback_origin(legacy_gateway_url or 'http://127.0.0.1:8642'))
        ports.add(legacy.port or (443 if legacy.scheme == 'https' else 80))
    for tenant, profile in profiles.items():
        directory = (config.parent / profile.directory.expanduser()).resolve()
        home = (directory / 'hermes-home').resolve()
        origin = _loopback_origin(profile.gateway_url)
        address = urlsplit(origin)
        if (not tenant.strip() or not profile.runtime_id.strip() or address.scheme != 'http'
                or not address.port or address.port in ports or profile.runtime_id in runtime_ids
                or directory not in home.parents
                or any(p == directory or p in directory.parents or directory in p.parents for p in occupied)):
            raise ValueError('Tenant profiles require distinct directories, runtime IDs and loopback HTTP ports')
        ports.add(address.port)
        occupied.append(directory)
        runtime_ids.add(profile.runtime_id)
        profiles[tenant] = profile.model_copy(update=dict(directory=directory, gateway_url=origin))
    return profiles
