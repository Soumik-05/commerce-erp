"""Who is calling. Built by core.deps from the token and the user row; imports nothing, so services and
core.audit can take a Ctx without importing core.deps."""
from dataclasses import dataclass


@dataclass
class Ctx:
    user_id: int
    tenant_id: int
    role: str
