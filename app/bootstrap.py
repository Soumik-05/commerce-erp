"""Create the first company + admin when signup is disabled:
    python -m app.bootstrap "J D Jones" admin@example.com 'a-long-password'
"""
import sys

from app.core.db import SessionLocal
from app.modules.identity import service as identity


def main(company: str, email: str, password: str):
    if len(password.encode()) > 72 or len(password) < 10:
        sys.exit("Password must be 10-72 bytes")
    with SessionLocal() as db:
        if identity.user_by_email(db, email.lower()):
            sys.exit("That email already exists")
        identity.create_company(db, company, email.lower(), password)
        db.commit()
        print(f"Created company '{company}' with admin {email.lower()}")


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    main(*sys.argv[1:])
