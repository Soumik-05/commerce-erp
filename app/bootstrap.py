"""Create the first company + admin when signup is disabled:
    python -m app.bootstrap "J D Jones" admin@example.com 'a-long-password' 27AAPFU0939F1ZV
The last argument is the company's GSTIN (its state comes from it; roadmap 1.4).
The admin sets up two-factor authentication at their first login. With BOOTSTRAP_TOTP_SECRET in the environment
(base32, at least 20 bytes; spaces, line breaks, lowercase and missing padding are fine; never on the command line)
they start with it on, under that secret, and the backup codes are printed once: for the smoke test's admin, whose
SMOKE_TOTP_SECRET is the same value (README).
"""
import os
import sys

from app.core.db import SessionLocal
from app.core.errors import DomainError
from app.modules.identity import service as identity


def main(company: str, email: str, password: str, gstin: str):
    if len(password.encode()) > 72 or len(password) < 10:
        sys.exit("Password must be 10-72 bytes")
    try:
        gstin = identity.checked_gstin(gstin)
    except DomainError as e:
        sys.exit(f"{e.message}: give the company's GSTIN as the last argument")
    given = os.getenv("BOOTSTRAP_TOTP_SECRET") or ""   # empty: not set
    secret = None
    if given:
        try:
            secret = identity.given_totp_secret(given)
        except ValueError as e:   # its lengths only, never the value
            sys.exit(f"BOOTSTRAP_TOTP_SECRET must be a base32 secret of at least 20 bytes, but {e}. See the README, "
                     "\"Two-factor authentication\".")
    with SessionLocal() as db:
        if identity.user_by_email(db, email.lower()):
            sys.exit("That email already exists")
        _, user = identity.create_company(db, company, email.lower(), password, gstin)
        codes = identity.enrol_with_secret(db, user, secret) if secret else None
        db.commit()
    print(f"Created company '{company}' with admin {email.lower()}")
    if codes:
        print("Two-factor authentication is on with BOOTSTRAP_TOTP_SECRET. Backup codes, each works once (keep them "
              "safe; they are not shown again):")
        print("\n".join(f"  {c}" for c in codes))


if __name__ == "__main__":
    if len(sys.argv) != 5:
        sys.exit(__doc__)
    main(*sys.argv[1:])
