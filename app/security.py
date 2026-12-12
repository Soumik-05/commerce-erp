PERMISSIONS = {
    "admin": {"*"},
    "purchaser": {"master.read", "purchase.write", "purchase.read", "inventory.read"},
    "warehouse": {"master.read", "purchase.receive", "purchase.read", "inventory.read",
                  "production.write", "production.read"},
    "sales": {"master.read", "sales.write", "sales.read", "inventory.read"},
    "accountant": {"master.read", "finance.write", "reports.read", "inventory.read",
                   "purchase.read", "sales.read", "production.read"},
}


def allowed(role: str, perm: str) -> bool:
    perms = PERMISSIONS.get(role, set())
    return "*" in perms or perm in perms
