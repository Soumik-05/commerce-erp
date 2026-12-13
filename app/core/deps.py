import jwt
from fastapi import Depends, HTTPException, Request, Response
from fastapi.routing import APIRoute
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.orm import Session

from app.modules.identity import service as identity

from .context import Ctx
from .db import get_db
from .security import decode_token

oauth2 = OAuth2PasswordBearer(tokenUrl="/auth/login")


def _id(value) -> int:
    """A database id from a token claim: a whole number (or its digits as text) in PostgreSQL's integer range.
    Exact on purpose: 1.5 or True is not id 1."""
    if isinstance(value, str) and value.isascii() and value.isdigit():
        value = int(value)
    if type(value) is not int or not 0 < value < 2**31:
        raise ValueError(value)
    return value


def _claims(token: str) -> tuple[int, int, int, float | None]:
    """(user id, tenant id, session id, issue time if the token has one) of a valid, unexpired token; 401
    otherwise. A token without a session (issued before sessions existed) is invalid."""
    try:
        p = decode_token(token)
    except jwt.PyJWTError:
        raise HTTPException(401, "Invalid or expired token")
    try:
        return _id(p["sub"]), _id(p["tid"]), _id(p["sid"]), None if p.get("iat") is None else float(p["iat"])
    except (KeyError, TypeError, ValueError):
        raise HTTPException(401, "Invalid token")


def current(token: str = Depends(oauth2), db: Session = Depends(get_db)) -> Ctx:
    uid, tid, sid, issued_at = _claims(token)
    user = identity.get_user(db, uid)
    if not user or not user.active or user.tenant_id != tid:
        raise HTTPException(401, "User not found or inactive")
    if identity.token_revoked(user, issued_at):
        raise HTTPException(401, "Session ended by a password change; sign in again")
    problem = identity.session_problem(db, user, sid)
    if problem == "ended":  # logout, reuse, reset, deactivation: ends its tokens at once
        raise HTTPException(401, "Session ended; sign in again")
    if problem == "mfa":  # an admin or approver whose session was opened without a code
        raise HTTPException(401, "Two-factor authentication required; sign in again")
    return Ctx(user.id, user.tenant_id, user.role, sid)  # role from DB, not the token


def require(perm: str):
    def dep(ctx: Ctx = Depends(current)) -> Ctx:
        if not identity.allowed(ctx.role, perm):
            raise HTTPException(403, f"Missing permission: {perm}")
        return ctx
    return dep


def _uses_token(dependant) -> bool:
    return any(d.call is oauth2 or _uses_token(d) for d in dependant.dependencies)


class AuthFirstRoute(APIRoute):
    """Every router uses this route class. FastAPI reads and parses the body before it runs any dependency, so a
    request with no valid token and a malformed body got 422, not 401 (R2). A route that needs a token checks it
    here, before the body is read; current() then loads the user as before."""

    def get_route_handler(self):
        handler = super().get_route_handler()
        if not _uses_token(self.dependant):
            return handler

        async def token_first(request: Request) -> Response:
            _claims(await oauth2(request))
            return await handler(request)
        return token_first
