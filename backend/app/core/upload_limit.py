"""Early bounded-body guard for multipart document uploads."""

from collections.abc import Awaitable, Callable

from app.core.config import settings

ASGIMessage = dict[str, object]
Receive = Callable[[], Awaitable[ASGIMessage]]
Send = Callable[[ASGIMessage], Awaitable[None]]


class DocumentUploadLimitMiddleware:
    """Bound request bytes before Starlette parses/spools multipart file content."""

    def __init__(self, app, *, multipart_overhead_bytes: int = 256 * 1024) -> None:
        self.app = app
        self.multipart_overhead_bytes = multipart_overhead_bytes

    async def __call__(self, scope: dict[str, object], receive: Receive, send: Send) -> None:
        path = str(scope.get("path", ""))
        invoice_upload = path == "/api/v1/documents"
        statement_upload = path.startswith("/api/v1/banking/accounts/") and path.endswith("/statement-previews")
        if scope.get("type") != "http" or scope.get("method") != "POST" or not (invoice_upload or statement_upload):
            await self.app(scope, receive, send)
            return

        max_file_bytes = settings.max_upload_file_size_bytes if invoice_upload else settings.max_bank_statement_size_bytes
        max_request_bytes = max_file_bytes + self.multipart_overhead_bytes
        headers = dict(scope.get("headers", []))
        content_length = headers.get(b"content-length")
        if content_length is not None:
            try:
                if int(content_length) > max_request_bytes:
                    await self._too_large(send)
                    return
            except ValueError:
                # Malformed/missing lengths are still bounded by receive counting below.
                pass

        received = 0

        async def bounded_receive() -> ASGIMessage:
            nonlocal received
            message = await receive()
            if message.get("type") == "http.request":
                body = message.get("body", b"")
                received += len(body)  # type: ignore[arg-type]
                if received > max_request_bytes:
                    raise _RequestTooLarge
            return message

        try:
            await self.app(scope, bounded_receive, send)
        except _RequestTooLarge:
            await self._too_large(send)

    @staticmethod
    async def _too_large(send: Send) -> None:
        body = (
            b'{"error_code":"FILE_TOO_LARGE","message":"Upload request exceeds the configured file size limit.",'
            b'"details":null}'
        )
        await send({
            "type": "http.response.start",
            "status": 413,
            "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())],
        })
        await send({"type": "http.response.body", "body": body})


class _RequestTooLarge(Exception):
    """Internal control flow for an over-limit streamed request body."""
