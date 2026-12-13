"""Who is calling. Built by core.deps from the token and the user row; imports nothing, so services and
core.audit can take a Ctx without importing core.deps."""
from dataclasses import dataclass


@dataclass
class Ctx:
    user_id: int
    tenant_id: int
    role: str
    session_id: int | None = None   # the login session of the request's access token (none outside a request)
