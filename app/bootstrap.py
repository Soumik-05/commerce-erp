"""Create the first company + admin when signup is disabled:
    python -m app.bootstrap "J D Jones" admin@example.com 'a-long-password'
"""
import sys

from sqlalchemy import select

from app.core.db import SessionLocal
from app.core.security import hash_password
from app.models import Tenant, User
from app.services import finance


def main(company: str, email: str, password: str):
    if len(password.encode()) > 72 or len(password) < 10:
        sys.exit("Password must be 10-72 bytes")
    with SessionLocal() as db:
        if db.scalar(select(User).where(User.email == email.lower())):
            sys.exit("That email already exists")
        t = Tenant(name=company)
        db.add(t)
        db.flush()
        finance.seed_accounts(db, t.id)
        db.add(User(tenant_id=t.id, email=email.lower(), role="admin", password_hash=hash_password(password)))
        db.commit()
        print(f"Created company '{company}' with admin {email.lower()}")


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    main(*sys.argv[1:])
