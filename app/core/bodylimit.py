"""Request body size limit: a pure ASGI middleware in front of the app (R2).

A declared Content-Length over the limit is refused before the app runs, so nothing is read, authenticated or
executed (an endpoint that takes no body would otherwise run and commit). A body without one (chunked) is counted
as it arrives and cut off at the limit. Invalid Content-Length headers are refused too."""
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

TOO_LARGE = "Request body is too large"


class BodyTooLarge(HTTPException):
    def __init__(self):
        super().__init__(413, TOO_LARGE)


class BodyLimit:
    def __init__(self, app: ASGIApp, limit: int, overrides: dict[str, int] | None = None):
        """limit in bytes; overrides maps a path prefix to its own limit."""
        self.app, self.limit, self.overrides = app, limit, overrides or {}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        limit = next((n for p, n in self.overrides.items() if scope["path"].startswith(p)), self.limit)
        declared = [v for k, v in scope["headers"] if k == b"content-length"]
        if declared:
            if len(declared) > 1 or not declared[0].isdigit():
                return await JSONResponse({"detail": "Invalid Content-Length"}, 400)(scope, receive, send)
            if len(declared[0]) > 15 or int(declared[0]) > limit:
                return await JSONResponse({"detail": TOO_LARGE}, 413)(scope, receive, send)

        seen, started = 0, False

        async def counted() -> Message:
            nonlocal seen
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > limit:
                    raise BodyTooLarge()  # inside an endpoint FastAPI answers it like any HTTPException
            return message

        async def tracked(message: Message) -> None:
            nonlocal started
            started = started or message["type"] == "http.response.start"
            await send(message)

        try:
            await self.app(scope, counted, tracked)
        except BodyTooLarge:
            if started:
                raise
            await JSONResponse({"detail": TOO_LARGE}, 413)(scope, receive, send)
