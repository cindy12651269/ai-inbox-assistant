"""Keyset pagination on (a time, id). A cursor names the last row of a page."""

from __future__ import annotations

import base64
import binascii
import uuid
from datetime import datetime
from typing import Any

from fastapi import HTTPException
from sqlalchemy import ColumnElement, and_, or_

from app.services.review import utc

MAX_PAGE = 100


def encode_cursor(created_at: datetime, row_id: uuid.UUID) -> str:
    raw = f"{utc(created_at).isoformat()}|{row_id}".encode()
    return base64.urlsafe_b64encode(raw).decode("ascii")


def _decode_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    try:
        created, row_id = base64.urlsafe_b64decode(cursor.encode("ascii")).decode().split("|")
        return utc(datetime.fromisoformat(created)), uuid.UUID(row_id)
    except (ValueError, OverflowError, binascii.Error, UnicodeError) as exc:
        raise HTTPException(422, "invalid cursor") from exc


def after(model: Any, cursor: str) -> ColumnElement[bool]:
    """The rows of `model` that come after the cursor."""
    created, row_id = _decode_cursor(cursor)
    return or_(model.created_at > created, and_(model.created_at == created, model.id > row_id))


def before(time: Any, row_id: Any, cursor: str) -> ColumnElement[bool]:
    """For lists that are newest first on (`time`, `row_id`): the rows that follow the cursor."""
    at, last_id = _decode_cursor(cursor)
    return or_(time < at, and_(time == at, row_id < last_id))
