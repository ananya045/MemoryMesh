"""FastAPI dependency: authentication + per-user isolation."""
from __future__ import annotations

from typing import Optional

from fastapi import Depends, Header, HTTPException, status

from app.config import settings


def require_api_key(
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
) -> None:
    if not settings.require_auth and not settings.api_key:
        return
    if not x_api_key or x_api_key != settings.api_key:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid X-API-Key header.",
        )


def get_user_id(
    x_user_id: str | None = Header(default=None, alias="X-User-Id"),
) -> str:
    """Every memory query is scoped to this id; cross-tenant reads are refused."""
    uid = (x_user_id or "default").strip()
    if not uid:
        raise HTTPException(status_code=400, detail="X-User-Id must not be blank.")
    return uid[:100]


def get_optional_user_id(
    x_user_id: str | None = Header(default=None, alias="X-User-Id"),
) -> Optional[str]:
    """Like get_user_id but returns None when the header was not sent, so a
    route can fall back to an explicitly supplied body user_id."""
    if x_user_id is None:
        return None
    uid = x_user_id.strip()
    if not uid:
        raise HTTPException(status_code=400, detail="X-User-Id must not be blank.")
    return uid[:100]


CurrentUser = Depends(get_user_id)
Authed = Depends(require_api_key)
