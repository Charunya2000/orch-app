"""
app/ROM/middleware.py
--------------------
FastAPI middleware that intercepts all /api/rom/ JSON responses and
guarantees that "success" is never true when the workflow is in an
error state.

This is the last-resort safety net — it runs AFTER the endpoint
handler returns, so stale bytecode, Pydantic-v2 enum coercion bugs,
or any other code path that forgets to set success=False are all caught
here before the response reaches the client.
"""
import json
import logging
from fastapi import Request, Response
from starlette.middleware.base import BaseHTTPMiddleware

logger = logging.getLogger("app.ROM.middleware")


def _response_has_error(data: dict) -> bool:
    """
    Return True ONLY when the response signals a fatal error state.
    We check status == "error" only.
    Non-fatal warnings (fallback extraction etc.) live in warning_message
    and do NOT affect success.
    """
    # Top-level status
    top_status = str(data.get("status", "")).strip().lower()
    # Nested workflow_state status
    ws = data.get("workflow_state", {})
    ws_status = str(ws.get("status", "")).strip().lower() if isinstance(ws, dict) else ""

    return top_status == "error" or ws_status == "error"


class ROMResponseSanitizer(BaseHTTPMiddleware):
    """
    Middleware registered in app/_appcourse.py via:
        from app.ROM.middleware import ROMResponseSanitizer
        app.add_middleware(ROMResponseSanitizer)

    For every /api/rom/ JSON response:
      - parse the body
      - if error signals are found and success == True  → force success = False
      - log a WARNING so the bug is visible in server output
    """

    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)

        # Only touch /api/rom/ endpoints
        if not request.url.path.startswith("/api/rom/"):
            return response

        content_type = response.headers.get("content-type", "")
        if "application/json" not in content_type:
            return response

        # Consume the streaming body
        body_bytes = b""
        async for chunk in response.body_iterator:
            body_bytes += chunk if isinstance(chunk, bytes) else chunk.encode("utf-8")

        # Parse JSON — pass through unchanged on failure
        try:
            data = json.loads(body_bytes)
        except (json.JSONDecodeError, UnicodeDecodeError):
            return Response(
                content=body_bytes,
                status_code=response.status_code,
                headers=dict(response.headers),
                media_type=response.media_type,
            )

        if not isinstance(data, dict):
            return Response(
                content=body_bytes,
                status_code=response.status_code,
                headers=dict(response.headers),
                media_type=response.media_type,
            )

        # Sanitize success flag
        if _response_has_error(data) and data.get("success") is True:
            ws = data.get("workflow_state", {}) if isinstance(data.get("workflow_state"), dict) else {}
            logger.warning(
                "[ROM_MIDDLEWARE] Correcting success=true→false | path=%s | "
                "top_status=%r | ws_status=%r | top_err=%s | ws_err=%s",
                request.url.path,
                str(data.get("status", "")).strip().lower(),
                str(ws.get("status", "")).strip().lower(),
                bool(data.get("error_message") or data.get("error")),
                bool(ws.get("error_message")),
            )
            data["success"] = False
            body_bytes = json.dumps(data, ensure_ascii=False).encode("utf-8")

        return Response(
            content=body_bytes,
            status_code=response.status_code,
            headers=dict(response.headers),
            media_type=response.media_type,
        )
