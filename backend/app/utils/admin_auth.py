"""Admin Bearer-token auth для admin endpoints.

В production должно быть заменено на полноценное EIP-712 admin signature.
Сейчас простой Bearer токен из env.
"""
from __future__ import annotations

import hmac

from litestar.connection import ASGIConnection
from litestar.exceptions import NotAuthorizedException
from litestar.handlers.base import BaseRouteHandler

from app.core.config import get_settings


async def require_admin_token(connection: ASGIConnection, _handler: BaseRouteHandler) -> None:
    """Guard: проверяет Authorization: Bearer <admin_api_token>."""
    auth_header = connection.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        raise NotAuthorizedException("Missing Bearer token")

    provided = auth_header[7:]
    expected = get_settings().admin_api_token

    if not hmac.compare_digest(provided.encode(), expected.encode()):
        raise NotAuthorizedException("Invalid admin token")
