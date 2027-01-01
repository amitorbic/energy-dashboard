"""Agent oversight, for company managers only.

Access is refused unless everything needed is present, so a broker's or a
customer's token, or one missing a claim, does not get in. The manager role is
read again from the users table, so taking it away works at once. Every
opening and every refusal is logged; when the log cannot be written, nothing
is shown.
"""
import logging

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from controllers import oversight
from middleware.auth import require_auth
from utils.database import get_db

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/oversight", tags=["Agent oversight"])
MANAGER = ("1", "admin")


async def _log(db: AsyncSession, user: dict, action: str, **about) -> None:
    try:
        await oversight.log(db, user, action, **about)
    except Exception as e:
        await db.rollback()
        logger.error("Oversight log could not be written: %s", type(e).__name__)
        raise HTTPException(503, "The oversight log is not available, so this screen stays closed.") from None


async def require_manager(user: dict = Depends(require_auth), db: AsyncSession = Depends(get_db)) -> dict:
    ok = (str(user.get("role")) in MANAGER and isinstance(user.get("modules"), list)
          and user.get("rep_id") is not None and "broker_id" not in user and user.get("user_id") is not None)
    if ok:
        role = (await db.execute(text("SELECT role FROM users WHERE uid = :u AND name = :n"),
                                 {"u": user["user_id"], "n": user.get("username")})).scalar()
        ok = str(role) in MANAGER
    if not ok:
        await _log(db, user, oversight.REFUSED)
        raise HTTPException(403, "Only a manager of the company can open this.")
    return user


async def _do(db: AsyncSession, action):
    try:
        return await action
    except LookupError as e:
        raise HTTPException(404, str(e)) from None
    except oversight.OversightError as e:
        raise HTTPException(409, str(e)) from None


@router.get("")
async def get_overview(db: AsyncSession = Depends(get_db), user: dict = Depends(require_manager)):
    await _log(db, user, oversight.OPENED)
    return await oversight.overview(db, user)


@router.get("/log")
async def get_log(db: AsyncSession = Depends(get_db), user: dict = Depends(require_manager)):
    return await oversight.history(db, user)


@router.get("/checks/{key}")
async def get_findings(key: str, looked_at: bool = False, db: AsyncSession = Depends(get_db),
                       user: dict = Depends(require_manager)):
    out = await _do(db, oversight.findings(db, user, key, looked_at))
    await _log(db, user, oversight.OPENED, check_key=key)
    return out


class Mark(BaseModel):
    ref_id: int
    fingerprint: str = Field(max_length=64)
    note: str = Field(min_length=1, max_length=500)
    looked_at: bool


@router.post("/checks/{key}/mark")
async def post_mark(key: str, body: Mark, db: AsyncSession = Depends(get_db), user: dict = Depends(require_manager)):
    await _do(db, oversight.mark(db, user, key, body.ref_id, body.fingerprint, body.note, body.looked_at))
    return {"success": True}
