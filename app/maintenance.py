"""Housekeeping. Run as the database OWNER: the app role cannot delete (with compose, in the migrate service:
docker compose run --rm migrate python -m app.maintenance ...).

  python -m app.maintenance purge-idempotency [days]   idempotency keys older than days (0 or more, default 7)
  python -m app.maintenance purge-sessions <days>      login sessions that ended or expired more than days ago (0 or
                                                       more), with their refresh tokens; active sessions stay
  python -m app.maintenance rotate-mfa-key             re-encrypts every two-factor secret with MFA_ENCRYPTION_KEY
                                                       (the previous keys in MFA_ENCRYPTION_KEYS_OLD); exit 1 if
                                                       some secret no key opens
  python -m app.maintenance reset-mfa <email>          a user who lost their authenticator app and backup codes,
                                                       even the only admin: their two-factor goes and their
                                                       sessions end (audited); they set it up again"""
import sys
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete

from app.core.context import Ctx
from app.core.db import SessionLocal
from app.core.idempotency import IdempotencyKey
from app.modules.identity import service as identity


def purge_idempotency(db, days: int = 7) -> int:
    """Idempotency keys only need to live as long as clients may retry. days must be 0 or more: a negative number
    would put the cutoff in the future and delete keys clients may still retry with."""
    if days < 0:
        raise ValueError("days must be 0 or more")
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    n = db.execute(delete(IdempotencyKey).where(IdempotencyKey.created_at < cutoff)).rowcount
    db.commit()
    return n


def _days(args: list[str], default: int | None = None) -> int:
    """The <days> of a purge: a whole number, 0 or more; left out, the command's default if it has one (purge-sessions
    has none). Anything else prints the usage."""
    if not args and default is not None:
        return default
    if len(args) != 1 or not args[0].isascii() or not args[0].isdigit():
        sys.exit(__doc__)
    return int(args[0])


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command == "purge-idempotency":
        days = _days(sys.argv[2:], default=7)
        with SessionLocal() as s:
            print(f"deleted {purge_idempotency(s, days)} keys")
    elif command == "purge-sessions":
        days = _days(sys.argv[2:])
        with SessionLocal() as s:
            sessions, tokens = identity.purge_sessions(s, days)
        print(f"deleted {sessions} sessions and {tokens} refresh tokens")
    elif command == "rotate-mfa-key" and len(sys.argv) == 2:
        with SessionLocal() as s:
            done = identity.rotate_mfa_key(s)
        print(f"re-encrypted {done.re_encrypted} secrets; {done.current} were under the current key")
        for email in done.failed:
            print(f"cannot decrypt the two-factor secret of {email}: its key is in neither MFA_ENCRYPTION_KEY nor "
                  "MFA_ENCRYPTION_KEYS_OLD", file=sys.stderr)
        sys.exit(1 if done.failed else 0)
    elif command == "reset-mfa" and len(sys.argv) == 3:
        email = sys.argv[2].strip().lower()
        with SessionLocal() as s:
            user = identity.user_by_email(s, email)
            if user is None:
                sys.exit(f"no user {email}")
            ctx = Ctx(user.id, user.tenant_id, user.role)   # no signed-in actor: the detail says who
            if not identity.reset_mfa(s, ctx, user, {"by": "app.maintenance"}):
                sys.exit(f"{email} has no two-factor authentication to reset")
            s.commit()
            required = identity.mfa_required(user.role)
        print(f"two-factor authentication reset for {email}; " + (
            "they set it up again at their next sign-in" if required else "it stays off until they turn it on again"))
    else:
        sys.exit(__doc__)
