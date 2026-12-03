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
