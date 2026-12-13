from hashlib import sha256
import json
from typing import Literal

from pydantic import BaseModel, ConfigDict


class ManagementPrincipal(BaseModel):
    model_config = ConfigDict(frozen=True)

    kind: Literal["management"] = "management"
    tenant_id: None = None
    principal_id: Literal["internal-admin"] = "internal-admin"
    client_id: None = None
    scopes: tuple[Literal["management"]] = ("management",)


class TenantPrincipal(BaseModel):
    model_config = ConfigDict(frozen=True)

    kind: Literal["tenant"] = "tenant"
    tenant_id: str
    principal_id: str
    client_id: str
    scopes: tuple[Literal["identity:read", "insurance:calculate"], ...] = (
        "identity:read", "insurance:calculate",
    )


Principal = ManagementPrincipal | TenantPrincipal


def tenant_owner_key(principal: TenantPrincipal) -> str:
    identity = json.dumps([principal.tenant_id, principal.principal_id], ensure_ascii=False, separators=(',', ':'))
    return sha256(identity.encode('utf8')).hexdigest()
